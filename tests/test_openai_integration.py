import json
from decimal import Decimal
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import select

from database.models import InferenceAttempt, RegisteredModel, RequestStatus, UsageEvent
from gateway.inference import admission
from gateway.providers.openai import KEY_HEADER, OPENAI_ENDPOINT, OPENAI_MODEL
from gateway.scripts.recover_inference import recover_stopped_gateway
from tests.test_inference_integration import inference_payload, mocked_provider, update_limits


@pytest.fixture
def openai_key():
    return "sk-" + uuid4().hex


@pytest.fixture
def openai_enabled(admin_client, approved_user, integration_db):
    endpoint = f"/admin/models/openai/{OPENAI_MODEL}"
    row = integration_db.get(RegisteredModel, ("openai", OPENAI_MODEL))
    was_enabled = row.enabled
    integration_db.rollback()
    assert admin_client.patch(endpoint, json={"enabled": True}).status_code == 200
    try:
        update_limits(
            admin_client, approved_user,
            allow_external_providers=True, openai_allowed_models=[OPENAI_MODEL],
        )
        yield
    finally:
        assert admin_client.patch(endpoint, json={"enabled": was_enabled}).status_code == 200


@pytest.fixture
def mock_openai(monkeypatch):
    original = httpx.AsyncClient

    def install(handler):
        def client(**kwargs):
            assert kwargs["trust_env"] is False
            assert kwargs["follow_redirects"] is False
            return original(transport=httpx.MockTransport(handler), **kwargs)

        monkeypatch.setattr(httpx, "AsyncClient", client)

    return install


def payload(**changes):
    return {
        "provider": "openai", "model": OPENAI_MODEL, "prompt": "Hello",
        "parameters": {"max_tokens": 32, "reasoning_effort": "low"},
        **changes,
    }


def completion(*, status="completed", usage=None, answer="Replies"):
    return {
        "status": status, "model": OPENAI_MODEL,
        "output": [
            {"type": "reasoning", "summary": []},
            {
                "type": "message", "role": "assistant", "content": [
                    {"type": "output_text", "text": answer},
                ],
            },
        ],
        "usage": usage,
    }


def test_openai_request_cost_and_metadata(
    authenticated_user, openai_enabled, openai_key, mock_openai, integration_db, caplog,
):
    calls = []

    def handler(request):
        assert str(request.url) == OPENAI_ENDPOINT
        assert request.method == "POST"
        assert request.headers["Authorization"] == f"Bearer {openai_key}"
        calls.append(json.loads(request.content))
        return httpx.Response(200, json=completion(
            usage={
                "input_tokens": 10, "output_tokens": 4, "total_tokens": 14,
                "input_tokens_details": {"cached_tokens": 2},
            },
        ))

    mock_openai(handler)
    with caplog.at_level("INFO"):
        response = authenticated_user.post(
            "/v1/inference", headers={KEY_HEADER: openai_key}, json=payload(),
        )
    assert response.status_code == 200
    result = response.json()
    assert result["provider"] == "openai"
    assert result["model"] == OPENAI_MODEL
    assert result["provider_status"] == "completed"
    assert result["parameters"] == {"max_tokens": 32, "reasoning_effort": "low"}
    assert result["usage"]["total_tokens"] == 14
    assert result["metrics"]["cached_input_tokens"] == 2
    assert result["metrics"]["metric_sources"]["cached_input_tokens"] == "provider_reported"
    assert Decimal(result["estimated_cost_usd"]) == Decimal("0.000003")
    assert calls == [{
        "model": OPENAI_MODEL, "input": "Hello", "max_output_tokens": 32,
        "reasoning": {"effort": "low"}, "store": False, "stream": False,
        "background": False, "service_tier": "default",
    }]
    assert openai_key not in response.text and openai_key not in caplog.text
    request_id = UUID(result["request_id"])
    row = integration_db.get(UsageEvent, request_id)
    assert row.api_key_id is None
    assert row.parameters == {"max_tokens": 32, "reasoning_effort": "low"}
    assert row.estimated_cost_usd == Decimal("0.000003")
    assert row.cached_input_tokens == 2
    assert row.reserved_total_tokens == 101
    assert integration_db.get(InferenceAttempt, request_id).provider == "openai"

    history = authenticated_user.get("/usage/requests", params={"provider": "openai"}).json()
    record, = history["items"]
    assert Decimal(record["estimated_cost_usd"]) == Decimal("0.000003")
    statistics = authenticated_user.get("/usage/statistics", params={"provider": "openai"}).json()
    assert statistics["summary"]["cost_samples"] == 1
    assert statistics["quotas"]["openai"]["daily"]["tokens"]["used"] == 14

    missing_key = authenticated_user.post("/v1/inference", json=payload())
    assert missing_key.status_code == 400
    assert len(calls) == 1


def test_openai_is_disabled_for_existing_accounts(
    authenticated_user, openai_key, admin_client, mock_openai,
):
    def unexpected(request):
        pytest.fail("A denied request reached OpenAI")

    mock_openai(unexpected)
    entry, = [item for item in admin_client.get("/admin/models").json() if item["provider"] == "openai"]
    assert entry["enabled"] is False
    denied = authenticated_user.post("/v1/inference", headers={KEY_HEADER: openai_key}, json=payload())
    assert denied.status_code == 403
    assert all(item["provider"] == "local" for item in authenticated_user.get("/models").json()["models"])


def test_openai_requires_session_allowlist_and_supported_input(
    authenticated_user, openai_enabled, openai_key, created_api_key, admin_client,
    approved_user, mock_openai,
):
    def unexpected(request):
        pytest.fail("A denied request reached OpenAI")

    mock_openai(unexpected)
    headers = {KEY_HEADER: openai_key}
    bearer = {"Authorization": f"Bearer {created_api_key['api_key']}"}
    assert any(item["provider"] == "openai" for item in authenticated_user.get("/models").json()["models"])
    assert all(
        item["provider"] == "local"
        for item in authenticated_user.get("/models", headers=bearer).json()["models"]
    )
    assert authenticated_user.post(
        "/v1/inference", headers={**headers, **bearer}, json=payload(),
    ).status_code == 403
    for bad_body in (
        payload(base_url="https://untrusted.invalid"),
        payload(parameters={"max_tokens": 32, "temperature": 0.1}),
        payload(parameters={"max_tokens": 32, "seed": 1}),
        payload(parameters={"max_tokens": 15}),
        payload(api_key=openai_key),
    ):
        denied = authenticated_user.post("/v1/inference", headers=headers, json=bad_body)
        assert denied.status_code == 422
        assert openai_key not in denied.text

    for invalid_headers in (
        {KEY_HEADER: "invalid key"},
        [(KEY_HEADER, openai_key), (KEY_HEADER, openai_key)],
    ):
        denied = authenticated_user.post("/v1/inference", headers=invalid_headers, json=payload())
        assert denied.status_code == 400
        assert openai_key not in denied.text
    assert authenticated_user.post(
        "/v1/inference", headers=headers, json=payload(prompt=openai_key),
    ).status_code == 400
    assert authenticated_user.post(
        "/v1/inference", headers=headers, json=payload(model="arbitrary"),
    ).status_code == 400

    update_limits(admin_client, approved_user, allow_external_providers=False)
    denied = authenticated_user.post("/v1/inference", headers=headers, json=payload())
    assert denied.status_code == 403 and denied.json()["detail"] == "External providers are restricted"
    update_limits(admin_client, approved_user, allow_external_providers=True, openai_allowed_models=[])
    denied = authenticated_user.post("/v1/inference", headers=headers, json=payload())
    assert denied.status_code == 403 and denied.json()["detail"] == "Access to this model is restricted"


@pytest.mark.parametrize(("setting", "message"), [
    ("openai_daily_request_limit", "Daily request"),
    ("openai_monthly_request_limit", "Monthly request"),
    ("openai_daily_token_limit", "Daily token"),
    ("openai_monthly_token_limit", "Monthly token"),
])
def test_openai_quota_denials_do_not_contact_provider(
    setting, message, authenticated_user, approved_user, admin_client, openai_enabled,
    openai_key, mock_openai, integration_db,
):
    update_limits(admin_client, approved_user, **{setting: 0})

    def unexpected(request):
        pytest.fail("An over-quota request reached OpenAI")

    mock_openai(unexpected)
    denied = authenticated_user.post("/v1/inference", headers={KEY_HEADER: openai_key}, json=payload())
    assert denied.status_code == 429
    assert denied.json()["detail"] == f"OpenAI {message} quota exceeded"
    assert integration_db.scalar(
        select(UsageEvent).where(UsageEvent.user_id == UUID(approved_user["user_id"])),
    ) is None


def test_openai_quota_independent_of_local_usage_and_invalid_usage_keeps_reservation(
    authenticated_user, approved_user, admin_client, openai_enabled, openai_key,
    mock_openai, mocked_provider,
):
    update_limits(admin_client, approved_user, openai_daily_request_limit=1)
    assert authenticated_user.post("/v1/inference", json=inference_payload()).status_code == 200
    mock_openai(lambda request: httpx.Response(200, json=completion(
        status="incomplete",
        usage={"input_tokens": "10", "output_tokens": 4, "total_tokens": 14},
    )))
    header = {KEY_HEADER: openai_key}
    first = authenticated_user.post("/v1/inference", headers=header, json=payload())
    assert first.status_code == 200
    assert first.json()["provider_status"] == "incomplete"
    assert first.json()["usage"]["total_tokens"] is None
    assert first.json()["estimated_cost_usd"] is None
    second = authenticated_user.post("/v1/inference", headers=header, json=payload())
    assert second.status_code == 429
    stats = authenticated_user.get("/usage/statistics").json()
    assert stats["quotas"]["daily"]["requests"]["used"] == 2
    assert stats["quotas"]["openai"]["daily"]["requests"]["used"] == 1
    assert stats["quotas"]["openai"]["daily"]["tokens"]["used"] == 101


@pytest.mark.parametrize(("upstream_status", "status", "code"), [
    (401, 502, "OPENAI_KEY_REJECTED"),
    (429, 429, "OPENAI_RATE_LIMIT"),
    (307, 502, "OPENAI_REDIRECT"),
])
def test_openai_errors_are_sanitized_and_redirects_are_never_followed(
    upstream_status, status, code, authenticated_user, openai_enabled, openai_key,
    mock_openai, integration_db, approved_user, caplog,
):
    called = []

    def handler(request):
        called.append(str(request.url))
        return httpx.Response(
            upstream_status,
            headers={"Location": "https://untrusted.invalid"},
            json={"error": {"message": openai_key}},
        )

    mock_openai(handler)
    with caplog.at_level("INFO"):
        response = authenticated_user.post(
            "/v1/inference", headers={KEY_HEADER: openai_key}, json=payload(),
        )
    assert response.status_code == status
    assert openai_key not in response.text and openai_key not in caplog.text
    assert called == [OPENAI_ENDPOINT]
    event = integration_db.scalar(
        select(UsageEvent).where(UsageEvent.user_id == UUID(approved_user["user_id"])),
    )
    assert event.error_code == code and event.status == RequestStatus.FAILED
    assert event.estimated_cost_usd is None and event.reserved_total_tokens == 101
    assert integration_db.get(InferenceAttempt, event.request_id).released_at is not None


def test_openai_timeout_keeps_capacity_and_local_recovery_leaves_it_occupied(
    authenticated_user, admin_client, openai_enabled, openai_key, mock_openai,
    integration_db, approved_user, mocked_provider, monkeypatch,
):
    def handler(request):
        raise httpx.ReadTimeout("simulated vendor timeout")

    mock_openai(handler)
    try:
        timed_out = authenticated_user.post("/v1/inference", headers={KEY_HEADER: openai_key}, json=payload())
        assert timed_out.status_code == 504
        event = integration_db.scalar(
            select(UsageEvent).where(UsageEvent.user_id == UUID(approved_user["user_id"])),
        )
        assert event.error_code == "OPENAI_TIMEOUT"
        assert recover_stopped_gateway() == 0
        assert integration_db.get(InferenceAttempt, event.request_id).released_at is None
        assert admin_client.post("/v1/inference", json=inference_payload()).status_code == 200
        assert authenticated_user.post("/v1/inference", json=inference_payload()).status_code == 429
    finally:
        assert recover_stopped_gateway("openai") == 1

    monkeypatch.setattr(admission, "OPENAI_GLOBAL_CONCURRENCY", 0)
    denied = authenticated_user.post("/v1/inference", headers={KEY_HEADER: openai_key}, json=payload())
    assert denied.status_code == 429
    assert denied.json()["detail"] == "OpenAI inference concurrency limit reached"


def test_openai_completion_cannot_echo_credential(
    authenticated_user, openai_enabled, openai_key, mock_openai, integration_db, approved_user,
):
    mock_openai(lambda request: httpx.Response(200, json=completion(answer=openai_key)))
    response = authenticated_user.post(
        "/v1/inference", headers={KEY_HEADER: openai_key}, json=payload(),
    )
    assert response.status_code == 502 and openai_key not in response.text
    usage = integration_db.scalar(
        select(UsageEvent).where(UsageEvent.user_id == UUID(approved_user["user_id"])),
    )
    assert usage.error_code == "OPENAI_RESPONSE_INVALID"
    assert usage.reserved_total_tokens == 101
