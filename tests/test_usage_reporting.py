from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from database.models import InferenceAttempt, RequestStatus, UsageEvent
from gateway.inference.admission import release_attempt
from gateway.main import app
from tests.test_inference_integration import inference_payload, mocked_provider


START = datetime(2025, 6, 1, tzinfo=timezone.utc)


def event(user_id, provider, *, started_at=START, reservation=0, **fields):
    return UsageEvent(
        user_id=user_id,
        provider=provider,
        model=fields.pop("model", "report-test-model"),
        started_at=started_at,
        status=fields.pop("status", RequestStatus.SUCCESS),
        reserved_input_tokens=reservation,
        reserved_total_tokens=reservation,
        **fields,
    )


@pytest.fixture
def reporting_data(authenticated_user, approved_user, admin_client, created_api_key, integration_db):
    user_id = UUID(approved_user["user_id"])
    other_user_id = UUID(admin_client.get("/auth/me").json()["user_id"])
    api_key_id = UUID(created_api_key["id"])
    provider = f"report-{uuid4().hex}"
    valid = event(
        user_id, provider, input_tokens=6, output_tokens=4, total_tokens=10,
        reservation=30, total_latency_ms=20, tokens_per_second=12, api_key_id=api_key_id,
        parameters={"prompt": "private-prompt-marker", "key": "private-secret-marker", "temperature": 0.2},
    )
    failed = event(
        user_id, provider, started_at=START + timedelta(minutes=1), status=RequestStatus.FAILED,
        reservation=15, total_latency_ms=40, http_status=502, error_code="BACKEND_UNAVAILABLE",
    )
    legacy = event(
        user_id, provider, started_at=START + timedelta(minutes=1), model="second-model",
        input_tokens=2, output_tokens=3, total_tokens=7, tokens_per_second=float("nan"),
    )
    running = event(
        user_id, provider, started_at=START + timedelta(minutes=2), model="second-model",
        reservation=8, status=RequestStatus.RUNNING,
    )
    other = event(other_user_id, provider, input_tokens=2, output_tokens=0, total_tokens=2)
    integration_db.add_all([valid, failed, legacy, running, other])
    integration_db.flush()
    data = {
        "provider": provider,
        "user_id": str(user_id),
        "other_user_id": str(other_user_id),
        "key_id": str(api_key_id),
        "valid": str(valid.request_id),
        "failed": str(failed.request_id),
        "legacy": str(legacy.request_id),
        "running": str(running.request_id),
        "other": str(other.request_id),
    }
    integration_db.commit()
    return data


def test_admin_model_usage_counts_distinct_users(authenticated_user, admin_client, reporting_data):
    params = {"provider": reporting_data["provider"]}
    admin = admin_client.get("/admin/usage/statistics", params=params)
    assert admin.status_code == 200
    counts = {row["model"]: row["distinct_users"] for row in admin.json()["by_model"]}
    assert counts == {"report-test-model": 2, "second-model": 1}
    filtered = admin_client.get("/admin/usage/statistics", params={**params, "status": "failed"})
    assert filtered.json()["by_model"][0]["distinct_users"] == 1
    user = authenticated_user.get("/usage/statistics", params=params)
    assert all(row["distinct_users"] is None for row in user.json()["by_model"])


def test_usage_authorization_and_admin_scope(
    authenticated_user, admin_client, created_api_key, reporting_data,
):
    data = reporting_data
    with TestClient(app) as anonymous:
        for path in ("/usage/requests", "/usage/statistics", "/admin/usage/requests"):
            assert anonymous.get(path).status_code == 401
        assert anonymous.get(
            "/usage/requests", headers={"Authorization": f"Bearer {created_api_key['api_key']}"},
        ).status_code == 401

    for endpoint in ("requests", "statistics"):
        assert authenticated_user.get(f"/admin/usage/{endpoint}").status_code == 403
        assert authenticated_user.get(
            f"/usage/{endpoint}", params={"user_id": data["other_user_id"]},
        ).status_code == 422
        assert admin_client.get(
            f"/admin/usage/{endpoint}", params={"user_id": str(uuid4())},
        ).status_code == 404

    params = {"provider": data["provider"]}
    own = authenticated_user.get("/usage/requests", params=params)
    assert own.status_code == 200
    assert own.headers["Cache-Control"] == "private, no-store"
    assert {row["request_id"] for row in own.json()["items"]} == {
        data[name] for name in ("valid", "failed", "legacy", "running")
    }
    platform = admin_client.get("/admin/usage/requests", params=params)
    assert platform.status_code == 200
    assert {row["user_id"] for row in platform.json()["items"]} == {
        data["user_id"], data["other_user_id"],
    }
    targeted = admin_client.get(
        "/admin/usage/requests", params={**params, "user_id": data["other_user_id"]},
    )
    assert [row["request_id"] for row in targeted.json()["items"]] == [data["other"]]

    platform_stats = admin_client.get("/admin/usage/statistics", params=params)
    assert platform_stats.status_code == 200
    assert platform_stats.headers["Cache-Control"] == "private, no-store"
    assert platform_stats.json()["summary"]["requests"] == 5
    assert platform_stats.json()["quotas"] is None
    targeted_stats = admin_client.get(
        "/admin/usage/statistics", params={**params, "user_id": data["other_user_id"]},
    )
    assert targeted_stats.status_code == 200
    assert targeted_stats.json()["summary"]["requests"] == 1
    assert targeted_stats.json()["quotas"] is not None


def test_request_history_time_boundaries_ties_and_newer_insertions(
    authenticated_user, integration_db, reporting_data,
):
    data = reporting_data
    params = {
        "provider": data["provider"],
        "start": "2025-06-01T01:00:00+01:00",
        "end": "2025-06-01T00:02:00Z",
        "limit": 1,
    }
    stats = authenticated_user.get(
        "/usage/statistics", params={k: v for k, v in params.items() if k != "limit"},
    )
    assert stats.json()["summary"]["requests"] == 3
    expected = sorted([data["failed"], data["legacy"]], reverse=True) + [data["valid"]]
    ids = []
    for index in range(3):
        response = authenticated_user.get("/usage/requests", params=params)
        assert response.status_code == 200
        page = response.json()
        ids.append(page["items"][0]["request_id"])
        if index == 0:
            integration_db.add(event(
                UUID(data["user_id"]), data["provider"],
                started_at=START + timedelta(seconds=90), input_tokens=2, output_tokens=0, total_tokens=2,
            ))
            integration_db.commit()
        if index < 2:
            assert page["next_cursor"] is not None
            params["cursor"] = page["next_cursor"]
    assert ids == expected
    assert page["next_cursor"] is None
    assert data["running"] not in ids


@pytest.mark.parametrize(("endpoint", "params"), [
    ("requests", {"limit": 101}),
    ("requests", {"cursor": "not-a-cursor"}),
    ("requests", {"start": "2025-06-01T00:00:00"}),
    ("statistics", {"start": "2025-06-02T00:00:00Z", "end": "2025-06-01T00:00:00Z"}),
    ("statistics", {"group_limit": 0}),
])
def test_reporting_filter_validation(authenticated_user, endpoint, params):
    assert authenticated_user.get(f"/usage/{endpoint}", params=params).status_code == 422


def test_usage_totals_groups_and_private_fields(authenticated_user, created_api_key, reporting_data):
    data = reporting_data
    params = {"provider": data["provider"], "group_limit": 1}
    response = authenticated_user.get("/usage/statistics", params=params)
    assert response.status_code == 200
    result = response.json()
    assert result["summary"] == {
        "requests": 4,
        "running": 1,
        "succeeded": 2,
        "failed": 1,
        "actual_usage_requests": 1,
        "actual_input_tokens": 6,
        "actual_output_tokens": 4,
        "actual_total_tokens": 10,
        "reserved_total_tokens": 53,
        "charged_tokens": None,
        "known_charged_tokens": 33,
        "unknown_charge_requests": 1,
        "average_latency_ms": 30,
        "latency_samples": 2,
        "average_tokens_per_second": 12,
        "throughput_samples": 1,
        "estimated_cost_usd": None,
        "cost_samples": 0,
    }
    assert result["more_models"] and result["more_api_keys"]
    assert result["by_api_key"][0]["api_key_id"] is None
    assert result["by_api_key"][0]["summary"]["requests"] == 3
    second = authenticated_user.get(
        "/usage/statistics", params={**params, "model_offset": 1, "key_offset": 1},
    ).json()
    assert not second["more_models"] and not second["more_api_keys"]
    assert second["by_model"][0]["provider"] == data["provider"]
    assert second["by_model"][0]["model"] == "second-model"
    assert second["by_api_key"][0]["api_key_id"] == data["key_id"]
    assert second["by_api_key"][0]["summary"]["charged_tokens"] == 10

    history = authenticated_user.get("/usage/requests", params={"provider": data["provider"]})
    assert history.status_code == 200
    records = {row["request_id"]: row for row in history.json()["items"]}
    valid = records[data["valid"]]
    assert valid["actual_usage"] == {"input_tokens": 6, "output_tokens": 4, "total_tokens": 10}
    assert valid["reservation"]["total_tokens"] == 30
    assert valid["charged_tokens"] == 10
    assert valid["parameters"] == {"temperature": 0.2}
    assert valid["metric_sources"]["total_latency_ms"] == "legacy_unspecified"
    assert valid["time_to_first_token_ms"] is None and valid["model_load_time_ms"] is None
    legacy = records[data["legacy"]]
    assert legacy["actual_usage"] is legacy["reservation"] is legacy["charged_tokens"] is None
    assert legacy["tokens_per_second"] is None
    failure = records[data["failed"]]
    assert failure["actual_usage"] is None and failure["charged_tokens"] == 15
    assert failure["http_status"] == 502 and failure["error_code"] == "BACKEND_UNAVAILABLE"
    for body in (response.text, history.text):
        assert "private-prompt-marker" not in body
        assert "private-secret-marker" not in body
        assert created_api_key["api_key"] not in body
    assert '"parameters"' not in response.text

    filtered = authenticated_user.get("/usage/requests", params={
        "provider": data["provider"], "api_key_id": data["key_id"],
        "model": "report-test-model", "status": "success",
    })
    assert [row["request_id"] for row in filtered.json()["items"]] == [data["valid"]]


def test_current_quotas_are_independent_of_report_filters(
    authenticated_user, approved_user, integration_db,
):
    user_id = UUID(approved_user["user_id"])
    now = datetime.now(timezone.utc)
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    month = day.replace(day=1)
    active_id = uuid4()
    integration_db.add_all([
        event(
            user_id, "local", started_at=now, reservation=25,
            input_tokens=8, output_tokens=2, total_tokens=10,
        ),
        event(user_id, "local", started_at=now, status=RequestStatus.FAILED, reservation=20),
        event(
            user_id, "local", started_at=month - timedelta(microseconds=1),
            status=RequestStatus.FAILED, reservation=90,
        ),
        InferenceAttempt(id=active_id, user_id=user_id, started_at=now),
    ])
    integration_db.commit()
    try:
        response = authenticated_user.get("/usage/statistics", params={"provider": "unmatched"})
        assert response.status_code == 200
        stats = response.json()
        assert stats["summary"]["requests"] == 0
        assert stats["summary"]["charged_tokens"] == 0
        assert stats["summary"]["actual_total_tokens"] is None
        assert stats["summary"]["average_latency_ms"] is None
        quota = stats["quotas"]
        assert datetime.fromisoformat(quota["daily"]["start"]) == day
        assert datetime.fromisoformat(quota["monthly"]["start"]) == month
        assert quota["daily"]["requests"] == {"limit": 100, "used": 2, "remaining": 98}
        assert quota["daily"]["tokens"] == {"limit": 20000, "used": 30, "remaining": 19970}
        assert quota["monthly"]["tokens"] == {"limit": 200000, "used": 30, "remaining": 199970}
        assert quota["rolling_requests"] == {"limit": 5, "used": 1, "remaining": 4}
        assert quota["concurrent_requests"] == {"limit": 1, "used": 1, "remaining": 0}
    finally:
        release_attempt(active_id)

    integration_db.add(event(user_id, "local", started_at=now, status=RequestStatus.FAILED))
    integration_db.commit()
    quota = authenticated_user.get("/usage/statistics").json()["quotas"]
    assert quota["daily"]["tokens"] == {"limit": 20000, "used": None, "remaining": None}
    assert quota["monthly"]["tokens"]["used"] is None


def test_inference_appears_in_history_and_key_statistics(
    authenticated_user, created_api_key, mocked_provider,
):
    inference = authenticated_user.post(
        "/v1/inference",
        headers={"Authorization": f"Bearer {created_api_key['api_key']}"},
        json=inference_payload(),
    )
    assert inference.status_code == 200
    params = {"api_key_id": created_api_key["id"]}
    history = authenticated_user.get("/usage/requests", params=params)
    assert history.status_code == 200
    record, = history.json()["items"]
    assert record["request_id"] == inference.json()["request_id"]
    assert record["reservation"]["total_tokens"] == 148
    assert record["actual_usage"]["total_tokens"] == record["charged_tokens"] == 50
    statistics = authenticated_user.get("/usage/statistics", params=params)
    assert statistics.status_code == 200
    key_summary, = statistics.json()["by_api_key"]
    assert key_summary["api_key_id"] == created_api_key["id"]
    assert key_summary["summary"]["charged_tokens"] == 50
