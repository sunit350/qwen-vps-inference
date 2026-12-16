import secrets
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from prometheus_client.parser import text_string_to_metric_families
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError

from database.models import InferenceAttempt, RequestStatus, UsageEvent
from gateway.inference.admission import release_attempt
from gateway.main import app
from gateway.monitoring import router as monitoring
from tests.test_inference_integration import MODEL, inference_payload, mocked_provider


def test_host_resources_requires_admin_and_reports_independent_sources(
    admin_client, authenticated_user, monkeypatch, tmp_path,
):
    endpoint = "/admin/system/resources"
    memory = tmp_path / "meminfo"
    memory.write_text("MemTotal: 1024 kB\nMemFree: 64 kB\nMemAvailable: 768 kB\n", encoding="ascii")
    monkeypatch.setattr(monitoring, "HOST_MEMINFO", memory)
    monkeypatch.setattr(monitoring, "HOST_APP_FILESYSTEM", tmp_path)
    with TestClient(app) as anonymous:
        assert anonymous.get(endpoint).status_code == 401
    assert authenticated_user.get(endpoint).status_code == 403

    response = admin_client.get(endpoint)
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "private, no-store"
    assert response.json()["memory"] == {
        "total_bytes": 1024 * 1024,
        "used_bytes": 256 * 1024,
        "available_bytes": 768 * 1024,
    }
    disk = response.json()["disk"]
    assert 0 < disk["total_bytes"] and 0 <= disk["available_bytes"] <= disk["total_bytes"]

    memory.write_text("MemTotal: invalid kB\n", encoding="ascii")
    assert admin_client.get(endpoint).json()["memory"] is None
    monkeypatch.setattr(monitoring, "HOST_APP_FILESYSTEM", tmp_path / "missing")
    assert admin_client.get(endpoint).json() == {"memory": None, "disk": None}


def test_live_model_resources_counts_running_users_and_uses_reported_allocations(
    admin_client, authenticated_user, approved_user, integration_db, monkeypatch,
):
    path = "/admin/system/models"
    model = f"memory-test-{uuid4().hex}"
    user = UUID(approved_user["user_id"])
    admin = UUID(admin_client.get("/auth/me").json()["user_id"])
    events = [
        UsageEvent(provider="local", model=model, user_id=owner, status=status)
        for owner, status in (
            (user, RequestStatus.RUNNING), (user, RequestStatus.RUNNING),
            (admin, RequestStatus.SUCCESS),
        )
    ]
    integration_db.add_all(events)
    integration_db.commit()
    monkeypatch.setattr(monitoring.resource_provider, "_model_inventory", lambda route: [{
        "id": model,
        "status": {"value": "loaded"},
        "memory": {"effective": {"devices": [
            {"kind": "host", "model": 10, "context": 20, "compute": 30},
            {"kind": "buffer_type", "name": "CPU_REPACK", "model": 5, "context": 0, "compute": 0},
            {"kind": "device", "name": "CUDA0", "model": 100, "context": 100, "compute": 100},
        ]}},
    }])
    try:
        assert authenticated_user.get(path).status_code == 403
        response = admin_client.get(path)
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "private, no-store"
        row = next(item for item in response.json()["items"] if item["model"] == model)
        assert row == {"provider": "local", "model": model, "active_users": 1,
                       "status": "loaded", "allocated_host_bytes": 65}
    finally:
        for event in events:
            integration_db.delete(event)
        integration_db.commit()


def _samples(payload):
    return {
        (sample.name, tuple(sorted(sample.labels.items()))): sample.value
        for family in text_string_to_metric_families(payload)
        for sample in family.samples
    }


def _metric(samples, name, **labels):
    return samples.get((name, tuple(sorted(labels.items()))), 0)


def test_metrics_route_is_disabled_by_default(client, monkeypatch):
    monkeypatch.delenv("GATEWAY_METRICS_TOKEN_FILE", raising=False)
    assert client.get("/internal/metrics").status_code == 404


def test_metrics_token_is_required_and_invalid_config_stays_private(client, monkeypatch, tmp_path):
    secret_file = tmp_path / "scraper-token"
    monkeypatch.setenv("GATEWAY_METRICS_TOKEN_FILE", str(secret_file))
    assert client.get("/internal/metrics").status_code == 503
    secret_file.write_text("too-short", encoding="ascii")
    assert client.get("/internal/metrics").status_code == 503
    token = secrets.token_urlsafe(32)
    secret_file.write_text(token + "\n", encoding="ascii")
    assert client.get("/internal/metrics").status_code == 401
    assert client.get("/internal/metrics", headers={"Authorization": "Bearer wrong"}).status_code == 401
    headers = [("Authorization", f"Bearer {token}"), ("Authorization", f"Bearer {token}")]
    assert client.get("/internal/metrics", headers=headers).status_code == 401
    response = client.get("/internal/metrics", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200 and token not in response.text
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["Content-Type"].startswith("text/plain")


def test_gateway_metrics_use_bounded_labels_and_match_validated_usage(
    authenticated_user, approved_user, integration_db, mocked_provider, tmp_path, monkeypatch,
):
    token = secrets.token_urlsafe(32)
    secret_file = tmp_path / "scraper-token"
    secret_file.write_text(token, encoding="ascii")
    monkeypatch.setenv("GATEWAY_METRICS_TOKEN_FILE", str(secret_file))
    headers = {"Authorization": f"Bearer {token}"}

    def scrape():
        return authenticated_user.get("/internal/metrics", headers=headers)

    previous = _samples(scrape().text)
    prompt = f"synthetic-{uuid4().hex}"
    assert authenticated_user.post(
        "/v1/inference", json={**inference_payload(), "prompt": prompt},
    ).status_code == 200
    # Arbitrary paths and query strings are never used as label values.
    assert authenticated_user.get(f"/{prompt}?user_hint={prompt}").status_code == 404

    active = uuid4()
    now = integration_db.scalar(select(func.now()))
    integration_db.add(InferenceAttempt(id=active, user_id=UUID(approved_user["user_id"]), started_at=now))
    integration_db.commit()
    try:
        response = scrape()
        assert response.status_code == 200
        assert prompt not in response.text and token not in response.text and MODEL not in response.text
        samples = _samples(response.text)
        for metric, labels, amount in (
            ("gateway_http_requests_total", {"operation": "inference", "status_class": "2xx"}, 1),
            ("gateway_http_requests_total", {"operation": "other", "status_class": "4xx"}, 1),
            ("gateway_inference_events_total", {"provider": "local", "outcome": "success"}, 1),
            ("gateway_inference_duration_seconds_count", {"provider": "local", "outcome": "success"}, 1),
            ("gateway_inference_reserved_tokens_total", {"provider": "local"}, 148),
            ("gateway_inference_reported_tokens_total", {"provider": "local", "direction": "input"}, 20),
            ("gateway_inference_reported_tokens_total", {"provider": "local", "direction": "output"}, 30),
        ):
            assert _metric(samples, metric, **labels) - _metric(previous, metric, **labels) == amount
        assert _metric(samples, "gateway_capacity_collection_success") == 1
        assert _metric(samples, "gateway_capacity_occupied", provider="local") == 1
    finally:
        release_attempt(active)
    assert _metric(_samples(scrape().text), "gateway_capacity_occupied", provider="local") == 0


def test_database_outage_does_not_replace_capacity_with_zero(client, tmp_path, monkeypatch):
    token = secrets.token_urlsafe(32)
    secret_file = tmp_path / "scraper-token"
    secret_file.write_text(token, encoding="ascii")
    monkeypatch.setenv("GATEWAY_METRICS_TOKEN_FILE", str(secret_file))

    def unavailable():
        raise OperationalError("private query", {}, RuntimeError("private details"))

    monkeypatch.setattr(monitoring, "SessionLocal", unavailable)
    result = client.get("/internal/metrics", headers={"Authorization": f"Bearer {token}"})
    assert result.status_code == 200
    assert "gateway_capacity_collection_success 0.0" in result.text
    assert "gateway_capacity_occupied" not in result.text and "private details" not in result.text
