import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import UUID, uuid4

import httpx
import pytest

from fastapi.testclient import TestClient
from sqlalchemy import select

from database.models import UsageEvent, RequestStatus

from gateway.main import app

from gateway.inference.service import local_provider

from gateway.schemas import (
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
    assert data["metrics"]["total_latency_ms"] == 500.0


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
    assert event.total_latency_ms == 500.0
    assert event.tokens_per_second == 60.0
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


def test_failed_inference_recorded(
    authenticated_user,
    approved_user,
    integration_db,
    monkeypatch,
    mocked_provider,
):

    async def mock_failure(request):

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
):

    update_limits(
        admin_client,
        approved_user,
        daily_request_limit=1,
        monthly_request_limit=100,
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
    update_limits(
        admin_client,
        approved_user,
        daily_token_limit=148,
        monthly_token_limit=10000,
    )

    cookies = dict(authenticated_user.cookies)

    barrier = Barrier(2, timeout=10)

    original_generate = local_provider.generate

    async def delayed_generate(request):
        await asyncio.sleep(0.5)
        return await original_generate(request)

    monkeypatch.setattr(
        local_provider,
        "generate",
        delayed_generate,
    )

    def send_request():
        with TestClient(app) as client:
            client.cookies.update(cookies)

            barrier.wait()

            response = client.post(
                "/v1/inference",
                json=inference_payload(max_tokens=128),
            )

            return response.status_code

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [
            executor.submit(send_request)
            for _ in range(2)
        ]

        statuses = [
            future.result(timeout=30)
            for future in futures
        ]

    assert sorted(statuses) == [200, 429]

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