import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from datetime import timedelta
from uuid import UUID, uuid4

import httpx
import pytest

from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update

from database.models import InferenceAttempt, UsageEvent, RequestStatus, UserSession

from gateway.main import app

from gateway.inference.service import local_provider
from gateway.inference import admission, service
from gateway.scripts.recover_inference import recover_stopped_gateway

from gateway.schemas import (
    InferenceRequest,
    InferenceResponse,
    TokenUsage,
    InferenceMetrics,
)


MODEL = "qwen3-0.6b-q4_k_m"


def inference_payload(
    model=MODEL,
    max_tokens=128,
):

    return {
        "provider": "local",
        "model": model,
        "prompt": "Explain machine learning.",
        "parameters": {
            "temperature": 0.2,
            "top_p": 1.0,
            "max_tokens": max_tokens,
        },
    }


@pytest.fixture
def mocked_provider(monkeypatch):
    async def mock_count_input_tokens(request):
        return 20
    async def mock_generate(request):

        await asyncio.sleep(0.05)

        return InferenceResponse(
            request_id=str(uuid4()),
            provider=request.provider,
            model=request.model,
            answer="This is a mocked LLM response.",
            parameters=request.parameters,
            usage=TokenUsage(
                input_tokens=20,
                output_tokens=30,
                total_tokens=50,
            ),
            metrics=InferenceMetrics(
                total_latency_ms=500.0,
                tokens_per_second=60.0,
            ),
        )

    monkeypatch.setattr(
        local_provider,
        "generate",
        mock_generate,
    )
    monkeypatch.setattr(
        local_provider,
        "count_input_tokens",
        mock_count_input_tokens,
    )


def update_limits(admin_client, user, **limits):

    response = admin_client.patch(
        f"/admin/users/{user['user_id']}/limits",
        json=limits,
    )

    assert response.status_code == 200


def get_usage_events(db, user):

    return db.scalars(
        select(UsageEvent).where(
            UsageEvent.user_id == UUID(user["user_id"])
        )
    ).all()


def test_successful_inference(
    authenticated_user,
    mocked_provider,
):

    response = authenticated_user.post(
        "/v1/inference",
        json=inference_payload(),
    )

    assert response.status_code == 200

    data = response.json()

    assert data["model"] == MODEL
    assert data["answer"] == "This is a mocked LLM response."
    assert data["usage"]["total_tokens"] == 50
    assert data["metrics"]["total_latency_ms"] > 0
    assert data["metrics"]["latency_scope"] == "gateway_request"


def test_usage_event_recorded(
    authenticated_user,
    integration_db,
    approved_user,
    mocked_provider,
):

    response = authenticated_user.post(
        "/v1/inference",
        json=inference_payload(),
    )

    assert response.status_code == 200

    request_id = UUID(
        response.json()["request_id"]
    )

    event = integration_db.get(
        UsageEvent,
        request_id,
    )

    assert event is not None
    assert event.user_id == UUID(approved_user["user_id"])
    assert event.status == RequestStatus.SUCCESS
    assert event.input_tokens == 20
    assert event.output_tokens == 30
    assert event.total_tokens == 50
    metrics = response.json()["metrics"]
    assert event.total_latency_ms == metrics["total_latency_ms"] > 0
    assert event.tokens_per_second == metrics["tokens_per_second"] > 0
    assert event.latency_scope == metrics["latency_scope"] == "gateway_request"
    assert event.http_status == 200
    assert event.completed_at is not None
    assert event.api_key_id is None


def test_api_key_usage_attribution(
    created_api_key,
    integration_db,
    approved_user,
    mocked_provider,
):

    with TestClient(app) as client:

        response = client.post(
            "/v1/inference",
            headers={
                "Authorization":
                    f"Bearer {created_api_key['api_key']}",
            },
            json=inference_payload(),
        )

    assert response.status_code == 200

    event = integration_db.get(
        UsageEvent,
        UUID(response.json()["request_id"]),
    )

    assert event is not None

    assert event.api_key_id == UUID(
        created_api_key["id"]
    )

    assert event.user_id == UUID(
        approved_user["user_id"]
    )


def test_restricted_model(
    authenticated_user,
    mocked_provider,
):

    response = authenticated_user.post(
        "/v1/inference",
        json=inference_payload(
            model="qwen3-8b-q4_k_m",
        ),
    )

    assert response.status_code == 403


def test_output_token_restriction(
    authenticated_user,
    mocked_provider,
):

    response = authenticated_user.post(
        "/v1/inference",
        json=inference_payload(
            max_tokens=1024,
        ),
    )

    assert response.status_code == 403


def test_daily_request_quota(
    authenticated_user,
    admin_client,
    approved_user,
    mocked_provider,
):

    update_limits(
        admin_client,
        approved_user,
        daily_request_limit=1,
        monthly_request_limit=100,
    )

    first = authenticated_user.post(
        "/v1/inference",
        json=inference_payload(),
    )

    second = authenticated_user.post(
        "/v1/inference",
        json=inference_payload(),
    )

    assert first.status_code == 200
    assert second.status_code == 429
    assert "daily" in second.json()["detail"].lower()


def test_monthly_request_quota(
    authenticated_user,
    admin_client,
    approved_user,
    mocked_provider,
):

    update_limits(
        admin_client,
        approved_user,
        daily_request_limit=100,
        monthly_request_limit=1,
    )

    first = authenticated_user.post(
        "/v1/inference",
        json=inference_payload(),
    )

    second = authenticated_user.post(
        "/v1/inference",
        json=inference_payload(),
    )

    assert first.status_code == 200
    assert second.status_code == 429
    assert "monthly" in second.json()["detail"].lower()


def test_denied_request_not_recorded(
    authenticated_user,
    admin_client,
    approved_user,
    integration_db,
    mocked_provider,
):

    update_limits(
        admin_client,
        approved_user,
        daily_request_limit=0,
    )

    response = authenticated_user.post(
        "/v1/inference",
        json=inference_payload(),
    )

    assert response.status_code == 429

    events = get_usage_events(
        integration_db,
        approved_user,
    )

    assert len(events) == 0


@pytest.mark.parametrize("backend_status", [None, 400])
def test_failed_inference_recorded(
    authenticated_user,
    approved_user,
    integration_db,
    monkeypatch,
    mocked_provider,
    backend_status,
):

    async def mock_failure(request):
        if backend_status is not None:
            backend_request = httpx.Request("POST", "http://127.0.0.1:1/v1/chat/completions")
            response = httpx.Response(backend_status, request=backend_request)
            response.raise_for_status()
        raise httpx.ConnectError(
            "Mocked backend unavailable"
        )

    monkeypatch.setattr(
        local_provider,
        "generate",
        mock_failure,
    )

    response = authenticated_user.post(
        "/v1/inference",
        json=inference_payload(),
    )

    assert response.status_code == 502

    events = get_usage_events(
        integration_db,
        approved_user,
    )

    assert len(events) == 1

    event = events[0]

    assert event.status == RequestStatus.FAILED
    assert event.http_status == 502
    assert event.error_code == "BACKEND_UNAVAILABLE"
    assert event.completed_at is not None
    assert integration_db.get(InferenceAttempt, event.request_id).released_at is not None


def test_chat_uses_shared_usage_tracking(
    authenticated_user,
    approved_user,
    integration_db,
    mocked_provider,
):

    response = authenticated_user.post(
        "/chat",
        json={
            "task_type": "general",
            "message": "Hello",
        },
    )

    assert response.status_code == 200

    events = get_usage_events(
        integration_db,
        approved_user,
    )

    assert len(events) == 1
    assert events[0].status == RequestStatus.SUCCESS
    assert events[0].total_tokens == 50


def test_atomic_concurrent_request_quota(
    authenticated_user,
    admin_client,
    approved_user,
    integration_db,
    mocked_provider,
    monkeypatch,
):
    monkeypatch.setattr(admission, "LOCAL_GLOBAL_CONCURRENCY", 2)

    update_limits(
        admin_client,
        approved_user,
        daily_request_limit=1,
        monthly_request_limit=100,
        max_concurrent_requests=2,
    )

    session_token = authenticated_user.cookies.get(
        "llm_session"
    )

    assert session_token is not None

    barrier = Barrier(2, timeout=10)

    def send_request():

        with TestClient(app) as client:

            barrier.wait()

            response = client.post(
                "/v1/inference",
                headers={
                    "Cookie":
                        f"llm_session={session_token}",
                },
                json=inference_payload(),
            )

            return response.status_code

    with ThreadPoolExecutor(max_workers=2) as executor:

        first = executor.submit(send_request)
        second = executor.submit(send_request)

        results = sorted([
            first.result(timeout=30),
            second.result(timeout=30),
        ])

    assert results == [200, 429]

    events = get_usage_events(
        integration_db,
        approved_user,
    )

    assert len(events) == 1
    assert events[0].status == RequestStatus.SUCCESS
def test_shared_admission_timestamp(
    authenticated_user,
    integration_db,
    mocked_provider,
    monkeypatch,
):
    from datetime import datetime, timezone
    from gateway.inference import service

    captured = {}

    original_validate = service.validate_request_quotas

    def capture_timestamp(*args, **kwargs):
        captured["admitted_at"] = kwargs["admitted_at"]
        return original_validate(*args, **kwargs)

    monkeypatch.setattr(
        service,
        "validate_request_quotas",
        capture_timestamp,
    )

    response = authenticated_user.post(
        "/v1/inference",
        json=inference_payload(),
    )

    assert response.status_code == 200

    event = integration_db.get(
        UsageEvent,
        UUID(response.json()["request_id"]),
    )

    assert event is not None
    assert event.started_at == captured["admitted_at"]
    assert event.started_at.tzinfo is not None
def test_token_reservation_recorded(
    authenticated_user,
    approved_user,
    integration_db,
    mocked_provider,
):
    response = authenticated_user.post(
        "/v1/inference",
        json=inference_payload(max_tokens=128),
    )

    assert response.status_code == 200

    events = get_usage_events(
        integration_db,
        approved_user,
    )

    assert len(events) == 1

    event = events[0]

    assert event.reserved_input_tokens == 20
    assert event.reserved_output_tokens == 128
    assert event.reserved_total_tokens == 148
    assert event.total_tokens == 50
    assert event.status == RequestStatus.SUCCESS
def test_daily_token_quota_exceeded(
    authenticated_user,
    approved_user,
    admin_client,
    integration_db,
    mocked_provider,
):
    update_limits(
        admin_client,
        approved_user,
        daily_token_limit=147,
        monthly_token_limit=10000,
    )

    response = authenticated_user.post(
        "/v1/inference",
        json=inference_payload(max_tokens=128),
    )

    assert response.status_code == 429
    assert "daily token" in (
        response.json()["detail"].lower()
    )

    assert len(
        get_usage_events(
            integration_db,
            approved_user,
        )
    ) == 0
def test_monthly_token_quota_exceeded(
    authenticated_user,
    approved_user,
    admin_client,
    integration_db,
    mocked_provider,
):
    update_limits(
        admin_client,
        approved_user,
        daily_token_limit=10000,
        monthly_token_limit=147,
    )

    response = authenticated_user.post(
        "/v1/inference",
        json=inference_payload(max_tokens=128),
    )

    assert response.status_code == 429
    assert "monthly token" in (
        response.json()["detail"].lower()
    )

    assert len(
        get_usage_events(
            integration_db,
            approved_user,
        )
    ) == 0
def test_exact_token_quota_boundary(
    authenticated_user,
    approved_user,
    admin_client,
    mocked_provider,
):
    update_limits(
        admin_client,
        approved_user,
        daily_token_limit=148,
        monthly_token_limit=148,
    )

    response = authenticated_user.post(
        "/v1/inference",
        json=inference_payload(max_tokens=128),
    )

    assert response.status_code == 200
def test_unused_token_reservation_released(
    authenticated_user,
    approved_user,
    admin_client,
    integration_db,
    mocked_provider,
):
    update_limits(
        admin_client,
        approved_user,
        daily_token_limit=198,
        monthly_token_limit=10000,
    )

    payload = inference_payload(max_tokens=128)

    first = authenticated_user.post(
        "/v1/inference",
        json=payload,
    )

    assert first.status_code == 200

    second = authenticated_user.post(
        "/v1/inference",
        json=payload,
    )

    assert second.status_code == 200

    third = authenticated_user.post(
        "/v1/inference",
        json=payload,
    )

    assert third.status_code == 429

    events = get_usage_events(
        integration_db,
        approved_user,
    )

    assert len(events) == 2

    assert sum(
        event.total_tokens for event in events
    ) == 100
def test_atomic_concurrent_token_quota(
    authenticated_user,
    approved_user,
    admin_client,
    integration_db,
    mocked_provider,
    monkeypatch,
):
    monkeypatch.setattr(admission, "LOCAL_GLOBAL_CONCURRENCY", 2)
    update_limits(
        admin_client,
        approved_user,
        daily_token_limit=148,
        monthly_token_limit=10000,
        max_concurrent_requests=2,
    )

    cookies = dict(authenticated_user.cookies)

    entered, finish = Event(), Event()

    original_generate = local_provider.generate

    async def delayed_generate(request):
        entered.set()
        assert await asyncio.to_thread(finish.wait, 10)
        return await original_generate(request)

    monkeypatch.setattr(
        local_provider,
        "generate",
        delayed_generate,
    )

    def send_request():
        with TestClient(app) as client:
            client.cookies.update(cookies)

            response = client.post(
                "/v1/inference",
                json=inference_payload(max_tokens=128),
            )

            return response.status_code

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(send_request)
        try:
            assert entered.wait(10)
            assert send_request() == 429
        finally:
            finish.set()
        assert first.result(timeout=10) == 200

    events = get_usage_events(
        integration_db,
        approved_user,
    )

    assert len(events) == 1
    assert events[0].reserved_total_tokens == 148
    assert events[0].total_tokens == 50
def test_failed_inference_retains_reservation(
    authenticated_user,
    approved_user,
    admin_client,
    integration_db,
    mocked_provider,
    monkeypatch,
):
    update_limits(
        admin_client,
        approved_user,
        daily_token_limit=148,
        monthly_token_limit=10000,
    )

    async def failed_generate(request):
        raise httpx.ConnectError("Mock backend failure")

    monkeypatch.setattr(
        local_provider,
        "generate",
        failed_generate,
    )

    payload = inference_payload(max_tokens=128)

    first = authenticated_user.post(
        "/v1/inference",
        json=payload,
    )

    assert first.status_code == 502

    second = authenticated_user.post(
        "/v1/inference",
        json=payload,
    )

    assert second.status_code == 429

    events = get_usage_events(
        integration_db,
        approved_user,
    )

    assert len(events) == 1

    event = events[0]

    assert event.status == RequestStatus.FAILED
    assert event.reserved_total_tokens == 148
    assert event.total_tokens is None
@pytest.mark.parametrize(
    "invalid_usage",
    [
        TokenUsage(
            input_tokens=None,
            output_tokens=None,
            total_tokens=None,
        ),
        TokenUsage(
            input_tokens=20,
            output_tokens=30,
            total_tokens=10,
        ),
        TokenUsage(
            input_tokens=-1,
            output_tokens=30,
            total_tokens=29,
        ),
        TokenUsage(
            input_tokens=0,
            output_tokens=0,
            total_tokens=0,
        ),
    ],
)
def test_invalid_usage_retains_reservation(
    authenticated_user,
    approved_user,
    admin_client,
    integration_db,
    mocked_provider,
    monkeypatch,
    invalid_usage,
):
    update_limits(
        admin_client,
        approved_user,
        daily_token_limit=148,
        monthly_token_limit=10000,
    )

    original_generate = local_provider.generate

    async def invalid_generate(request):
        response = await original_generate(request)

        return response.model_copy(
            update={"usage": invalid_usage}
        )

    monkeypatch.setattr(
        local_provider,
        "generate",
        invalid_generate,
    )

    payload = inference_payload(max_tokens=128)

    first = authenticated_user.post(
        "/v1/inference",
        json=payload,
    )

    assert first.status_code == 200

    second = authenticated_user.post(
        "/v1/inference",
        json=payload,
    )

    assert second.status_code == 429

    events = get_usage_events(
        integration_db,
        approved_user,
    )

    assert len(events) == 1

    event = events[0]

    assert event.status == RequestStatus.SUCCESS
    assert event.reserved_total_tokens == 148
    assert event.input_tokens is None
    assert event.output_tokens is None
    assert event.total_tokens is None
def test_token_overconsumption_recorded(
    authenticated_user,
    approved_user,
    admin_client,
    integration_db,
    mocked_provider,
    monkeypatch,
):
    update_limits(
        admin_client,
        approved_user,
        daily_token_limit=298,
        monthly_token_limit=10000,
    )

    original_generate = local_provider.generate

    async def excessive_generate(request):
        response = await original_generate(request)

        return response.model_copy(
            update={
                "usage": TokenUsage(
                    input_tokens=20,
                    output_tokens=140,
                    total_tokens=160,
                )
            }
        )

    monkeypatch.setattr(
        local_provider,
        "generate",
        excessive_generate,
    )

    payload = inference_payload(max_tokens=128)

    first = authenticated_user.post(
        "/v1/inference",
        json=payload,
    )

    assert first.status_code == 200

    second = authenticated_user.post(
        "/v1/inference",
        json=payload,
    )

    assert second.status_code == 429

    events = get_usage_events(
        integration_db,
        approved_user,
    )

    assert len(events) == 1
    assert events[0].reserved_total_tokens == 148
    assert events[0].total_tokens == 160
def test_context_window_exceeded(
    authenticated_user,
    approved_user,
    integration_db,
    mocked_provider,
    monkeypatch,
):
    async def large_prompt(request):
        return 2000

    monkeypatch.setattr(
        local_provider,
        "count_input_tokens",
        large_prompt,
    )

    response = authenticated_user.post(
        "/v1/inference",
        json=inference_payload(max_tokens=128),
    )

    assert response.status_code == 400

    assert "context" in (
        response.json()["detail"].lower()
    )

    assert len(
        get_usage_events(
            integration_db,
            approved_user,
        )
    ) == 0
@pytest.mark.parametrize(
    "error,expected_status",
    [
        (httpx.ConnectError("Backend unavailable"), 502),
        (httpx.ReadTimeout("Backend timeout"), 504),
        (ValueError("Invalid tokenization response"), 502),
    ],
)
def test_tokenization_failure(
    authenticated_user,
    approved_user,
    integration_db,
    mocked_provider,
    monkeypatch,
    error,
    expected_status,
):
    async def failed_tokenization(request):
        raise error

    monkeypatch.setattr(
        local_provider,
        "count_input_tokens",
        failed_tokenization,
    )

    response = authenticated_user.post(
        "/v1/inference",
        json=inference_payload(max_tokens=128),
    )

    assert response.status_code == expected_status

    assert len(
        get_usage_events(
            integration_db,
            approved_user,
        )
    ) == 0

    active = integration_db.scalar(
        select(InferenceAttempt).where(
            InferenceAttempt.user_id == UUID(approved_user["user_id"])
        )
    )
    assert active is not None
    if isinstance(error, httpx.ReadTimeout):
        try:
            assert active.released_at is None
            blocked = authenticated_user.post("/v1/inference", json=inference_payload())
            assert blocked.status_code == 429
            assert "Retry-After" not in blocked.headers
        finally:
            assert recover_stopped_gateway() == 1
    else:
        assert active.released_at is not None


def test_rolling_rpm_across_keys_and_session(
    authenticated_user, created_api_key, admin_client, approved_user,
    integration_db, mocked_provider, monkeypatch,
):
    update_limits(admin_client, approved_user, requests_per_minute=2)
    second = authenticated_user.post("/auth/api-keys", json={"name": "Second"})
    assert second.status_code == 201
    keys = [created_api_key["api_key"], second.json()["api_key"]]

    async def oversized(request):
        return 2048

    with monkeypatch.context() as patch:
        patch.setattr(local_provider, "count_input_tokens", oversized)
        assert authenticated_user.post("/v1/inference", json=inference_payload()).status_code == 400
    first_key = {"Authorization": f"Bearer {keys[0]}"}
    second_key = {"Authorization": f"Bearer {keys[1]}"}
    assert authenticated_user.post(
        "/v1/inference", json=inference_payload(), headers=first_key,
    ).status_code == 200
    denied = authenticated_user.post(
        "/v1/inference", json=inference_payload(), headers=second_key,
    )
    assert denied.status_code == 429
    assert 1 <= int(denied.headers["Retry-After"]) <= 60
    assert len(get_usage_events(integration_db, approved_user)) == 1

    oldest = integration_db.scalar(
        select(InferenceAttempt.id)
        .where(InferenceAttempt.user_id == UUID(approved_user["user_id"]))
        .order_by(InferenceAttempt.started_at)
        .limit(1)
    )
    integration_db.execute(
        update(InferenceAttempt).where(InferenceAttempt.id == oldest)
        .values(started_at=func.clock_timestamp() - timedelta(seconds=60))
    )
    integration_db.commit()
    assert authenticated_user.post(
        "/v1/inference", json=inference_payload(), headers=second_key,
    ).status_code == 200


@pytest.mark.parametrize(
    "limit", ["requests_per_minute", "max_concurrent_requests", "global"],
)
def test_zero_protection_limits(
    limit, authenticated_user, admin_client, approved_user, monkeypatch,
):
    if limit == "global":
        monkeypatch.setattr(admission, "LOCAL_GLOBAL_CONCURRENCY", 0)
    else:
        update_limits(admin_client, approved_user, **{limit: 0})

    async def unexpected(request):
        pytest.fail("A denied request reached tokenization")

    monkeypatch.setattr(local_provider, "count_input_tokens", unexpected)
    response = authenticated_user.post("/v1/inference", json=inference_payload())
    assert response.status_code == 429
    assert "Retry-After" not in response.headers


@pytest.mark.parametrize("global_limit", [1, 2])
def test_concurrency_covers_tokenization(
    global_limit, authenticated_user, admin_client, approved_user,
    integration_db, mocked_provider, monkeypatch,
):
    monkeypatch.setattr(admission, "LOCAL_GLOBAL_CONCURRENCY", global_limit)
    entered, finish = Event(), Event()

    async def tokenize(request):
        if request.prompt == "held":
            entered.set()
            assert await asyncio.to_thread(finish.wait, 10)
        return 20

    monkeypatch.setattr(local_provider, "count_input_tokens", tokenize)
    payload = inference_payload()
    with ThreadPoolExecutor(max_workers=1) as executor:
        pending = executor.submit(
            authenticated_user.post, "/v1/inference", json={**payload, "prompt": "held"},
        )
        try:
            assert entered.wait(10)
            assert get_usage_events(integration_db, approved_user) == []
            with TestClient(app, cookies=dict(authenticated_user.cookies)) as other:
                same_user = other.post("/v1/inference", json=payload)
            assert same_user.status_code == 429
            assert "User inference concurrency" in same_user.json()["detail"]
            other_user = admin_client.post("/v1/inference", json=payload)
            assert other_user.status_code == (429 if global_limit == 1 else 200)
            if global_limit == 1:
                assert "Local inference concurrency" in other_user.json()["detail"]
        finally:
            finish.set()
        assert pending.result(timeout=10).status_code == 200
    assert admin_client.post("/v1/inference", json=payload).status_code == 200


@pytest.mark.parametrize("credential", ["api_key", "session"])
def test_revocation_during_tokenization(
    credential, authenticated_user, created_api_key, approved_user,
    integration_db, monkeypatch,
):
    entered, finish = Event(), Event()

    async def tokenize(request):
        entered.set()
        assert await asyncio.to_thread(finish.wait, 10)
        return 20

    async def unexpected(request):
        pytest.fail("A revoked credential reached generation")

    monkeypatch.setattr(local_provider, "count_input_tokens", tokenize)
    monkeypatch.setattr(local_provider, "generate", unexpected)
    headers = {}
    auth = session_auth(integration_db, approved_user)
    if credential == "api_key":
        headers = {"Authorization": f"Bearer {created_api_key['api_key']}"}
        auth = service.AuthContext(
            user_id=auth.user_id, api_key_id=UUID(created_api_key["id"]), auth_method="api_key",
        )
    with ThreadPoolExecutor(max_workers=1) as executor:
        pending = executor.submit(
            authenticated_user.post, "/v1/inference", json=inference_payload(), headers=headers,
        )
        try:
            assert entered.wait(10)
            with TestClient(app, cookies=dict(authenticated_user.cookies)) as revoker:
                if credential == "api_key":
                    revoked = revoker.delete(f"/auth/api-keys/{created_api_key['id']}")
                else:
                    revoked = revoker.post("/auth/logout")
                assert revoked.status_code == 200
        finally:
            finish.set()
        assert pending.result(timeout=10).status_code == 401
    assert get_usage_events(integration_db, approved_user) == []
    with pytest.raises(HTTPException) as denied:
        admission.admit_attempt(
            uuid4(), auth, InferenceRequest.model_validate(inference_payload()),
        )
    assert denied.value.status_code == 401


def test_cancelled_generation_keeps_capacity_and_reservation(
    authenticated_user, approved_user, integration_db, mocked_provider, monkeypatch,
):
    auth = session_auth(integration_db, approved_user)

    async def cancel_generation():
        entered = asyncio.Event()

        async def generate(request):
            entered.set()
            await asyncio.Future()

        monkeypatch.setattr(local_provider, "generate", generate)
        pending = asyncio.create_task(service.execute_inference(
            InferenceRequest.model_validate(inference_payload()), auth,
        ))
        await asyncio.wait_for(entered.wait(), 10)
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending

    asyncio.run(cancel_generation())
    try:
        event, = get_usage_events(integration_db, approved_user)
        assert event.error_code == "REQUEST_CANCELLED"
        assert event.status == RequestStatus.FAILED
        assert event.reserved_total_tokens == 148
        attempt = integration_db.get(InferenceAttempt, event.request_id)
        assert attempt.released_at is None
    finally:
        assert recover_stopped_gateway() == 1


def session_auth(db, user):
    user_id = UUID(user["user_id"])
    session_id = db.scalar(select(UserSession.id).where(UserSession.user_id == user_id))
    return service.AuthContext(user_id=user_id, session_id=session_id)


def test_crash_recovery_marks_abandoned_usage_and_preserves_charge(
    authenticated_user, approved_user, integration_db, mocked_provider,
):
    auth = session_auth(integration_db, approved_user)
    request = InferenceRequest.model_validate(inference_payload())
    attempt_id = uuid4()
    admission.admit_attempt(attempt_id, auth, request)
    service.record_start(attempt_id, auth, request, 20)
    integration_db.execute(
        update(InferenceAttempt).where(InferenceAttempt.id == attempt_id)
        .values(started_at=func.clock_timestamp() - timedelta(hours=2))
    )
    integration_db.commit()
    try:
        blocked = authenticated_user.post("/v1/inference", json=inference_payload())
        assert blocked.status_code == 429
    finally:
        assert recover_stopped_gateway() == 1
    assert recover_stopped_gateway() == 0
    event = integration_db.get(UsageEvent, attempt_id)
    assert event.status == RequestStatus.FAILED
    assert event.error_code == "GATEWAY_RECOVERY"
    assert event.reserved_total_tokens == 148
    assert authenticated_user.post("/v1/inference", json=inference_payload()).status_code == 200


@pytest.mark.parametrize("legacy_output, expected", [(30, 200), (31, 429), (None, 429)])
def test_legacy_token_accounting(
    legacy_output, expected, authenticated_user, approved_user, integration_db, mocked_provider,
):
    integration_db.add(UsageEvent(
        user_id=UUID(approved_user["user_id"]), provider="local", model=MODEL,
        status=RequestStatus.SUCCESS, input_tokens=20, output_tokens=legacy_output, total_tokens=50,
    ))
    integration_db.commit()
    assert authenticated_user.post(
        "/v1/inference", json=inference_payload(),
    ).status_code == expected
