import asyncio
import json
from types import SimpleNamespace
from uuid import UUID

import httpx
import pytest

from database.models import InferenceAttempt, RequestStatus, UsageEvent
from gateway.inference import service
from gateway.main import app
from gateway.providers import llamacpp
from gateway.scripts.recover_inference import recover_stopped_gateway
from tests.test_inference_integration import inference_payload


def _wire(payload: dict | str) -> bytes:
    data = json.dumps(payload) if isinstance(payload, dict) else payload
    return f"data: {data}\n\n".encode()


def _events(body):
    return [
        (lines[0].removeprefix("event: "), json.loads(lines[1].removeprefix("data: ")))
        for frame in body.strip().split("\n\n") if (lines := frame.splitlines())
    ]


class TimedStream(httpx.AsyncByteStream):
    def __init__(self, chunks, clock):
        self.chunks = chunks
        self.clock = clock
        self.closed = False

    async def __aiter__(self):
        for instant, chunk in self.chunks:
            self.clock.now = instant
            yield chunk

    async def aclose(self):
        self.closed = True


@pytest.fixture
def backend(monkeypatch):
    clock = SimpleNamespace(now=10.0)
    monkeypatch.setattr(service, "time", SimpleNamespace(perf_counter=lambda: clock.now))
    client = httpx.AsyncClient

    async def tokenize(request):
        clock.now = 11.0
        return 20

    monkeypatch.setattr(service.local_provider, "count_input_tokens", tokenize)

    def install(handler):
        monkeypatch.setattr(
            httpx, "AsyncClient",
            lambda **options: client(transport=httpx.MockTransport(handler), **options),
        )

    return clock, install


TIMINGS = {"prompt_ms": 24.5, "predicted_ms": 135.0, "cache_n": 8}
USAGE = {"prompt_tokens": 20, "completion_tokens": 5, "total_tokens": 25}


def test_stream_measures_first_text_and_persists_provider_timings(
    authenticated_user, integration_db, backend,
):
    clock, install = backend
    role = _wire({"choices": [{"delta": {"role": "assistant", "reasoning_content": "hidden"}}]})
    first = _wire({"choices": [{"delta": {"content": "Hello"}}]})
    second = _wire({"choices": [{"delta": {"content": " world"}}]})
    timings = _wire({"choices": [{"delta": {}, "finish_reason": "stop"}], "timings": TIMINGS})
    usage = _wire({"choices": [], "usage": USAGE})
    stream = TimedStream([
        (11.25, role), (11.5, first[:-2]), (12.0, first[-2:]),
        (13.0, second), (13.25, timings), (13.5, usage), (14.0, _wire("[DONE]")),
    ], clock)

    def handler(request):
        assert request.url.path == "/v1/chat/completions"
        body = json.loads(request.content)
        assert body["stream"] is True and body["stream_options"] == {"include_usage": True}
        assert (body["top_k"], body["repeat_penalty"], body["seed"]) == (0, 1.15, 123)
        return httpx.Response(200, stream=stream, headers={"Content-Type": "text/event-stream"})

    install(handler)
    payload = inference_payload()
    payload["parameters"].update(top_k=0, repeat_penalty=1.15, seed=123)
    response = authenticated_user.post("/v1/inference/stream", json=payload)
    assert response.status_code == 200 and stream.closed
    assert response.headers["Content-Type"].startswith("text/event-stream")
    events = _events(response.text)
    assert [name for name, _ in events] == ["start", "delta", "delta", "complete"]
    assert [data["text"] for _, data in events[1:-1]] == ["Hello", " world"]
    assert "hidden" not in response.text
    final = events[-1][1]
    request_id = final["request_id"]
    assert final["usage"]["total_tokens"] == 25
    assert "answer" not in final
    metrics = final["metrics"]
    assert metrics["latency_scope"] == "gateway_request"
    assert metrics["total_latency_ms"] == 4000
    assert metrics["time_to_first_token_ms"] == 2000
    assert metrics["tokens_per_second"] == 1.25
    assert metrics["prompt_eval_ms"] == 24.5 and metrics["decode_ms"] == 135
    assert metrics["cached_input_tokens"] == 8
    assert metrics["model_load_time_ms"] is None
    assert metrics["metric_sources"]["time_to_first_token_ms"] == "gateway_observed"
    assert metrics["metric_sources"]["prompt_eval_ms"] == "provider_reported"
    assert metrics["metric_sources"]["model_load_time_ms"] == "unavailable"
    usage_row = integration_db.get(UsageEvent, UUID(request_id))
    assert usage_row.status == RequestStatus.SUCCESS and usage_row.total_tokens == 25
    assert usage_row.time_to_first_token_ms == 2000
    assert usage_row.prompt_eval_ms == 24.5 and usage_row.cached_input_tokens == 8
    capacity = integration_db.get(InferenceAttempt, UUID(request_id))
    assert capacity.released_at is not None
    history = authenticated_user.get("/usage/requests")
    assert history.status_code == 200
    record, = history.json()["items"]
    assert record["parameters"]["seed"] == 123 and record["parameters"]["top_k"] == 0
    assert record["decode_ms"] == 135 and record["time_to_first_token_ms"] == 2000
    assert record["metric_sources"] == metrics["metric_sources"]


def test_non_streaming_timing_and_invalid_provider_metrics(authenticated_user, backend):
    clock, install = backend

    def handler(request):
        clock.now = 13.0
        return httpx.Response(200, json={
            "choices": [{"message": {"content": "Hello"}}],
            "usage": {**USAGE, "prompt_tokens_details": {"cached_tokens": True}},
            "timings": {"prompt_ms": 0, "predicted_ms": -2, "cache_n": 21, "load_ms": 5},
        })

    install(handler)
    response = authenticated_user.post("/v1/inference", json=inference_payload())
    assert response.status_code == 200
    metrics = response.json()["metrics"]
    assert metrics["total_latency_ms"] == 3000
    assert metrics["time_to_first_token_ms"] is None
    assert metrics["prompt_eval_ms"] == 0
    assert metrics["decode_ms"] is metrics["cached_input_tokens"] is metrics["model_load_time_ms"] is None


def test_stream_context_and_quota_rejections_stay_http_errors(
    authenticated_user, backend, admin_client, approved_user, monkeypatch,
):
    _, install = backend
    install(lambda request: pytest.fail("A denied request reached generation"))

    async def oversized_context(request):
        return 4000

    with monkeypatch.context() as patch:
        patch.setattr(service.local_provider, "count_input_tokens", oversized_context)
        response = authenticated_user.post("/v1/inference/stream", json=inference_payload())
        assert response.status_code == 400
        assert "context" in response.json()["detail"]
    updates = admin_client.patch(
        f"/admin/users/{approved_user['user_id']}/limits", json={"daily_request_limit": 0},
    )
    assert updates.status_code == 200
    response = authenticated_user.post("/v1/inference/stream", json=inference_payload())
    assert response.status_code == 429
    assert response.json()["detail"] == "Daily request quota exceeded"


def test_stream_without_visible_text_or_usage_leaves_metrics_unknown(
    authenticated_user, integration_db, backend,
):
    clock, install = backend
    stream = TimedStream([
        (11.5, _wire({"choices": [{"delta": {"reasoning_content": "hidden"}}]})),
        (12.0, _wire("[DONE]")),
    ], clock)
    install(lambda request: httpx.Response(200, stream=stream))
    response = authenticated_user.post("/v1/inference/stream", json=inference_payload())
    assert response.status_code == 200 and stream.closed
    events = _events(response.text)
    assert [name for name, _ in events] == ["start", "complete"]
    result = events[-1][1]
    assert result["metrics"]["time_to_first_token_ms"] is None
    assert result["metrics"]["metric_sources"]["time_to_first_token_ms"] == "unavailable"
    assert result["metrics"]["tokens_per_second"] is None
    request_id = UUID(result["request_id"])
    row = integration_db.get(UsageEvent, request_id)
    assert row.status == RequestStatus.SUCCESS and row.total_tokens is None
    assert row.reserved_total_tokens == 148
    assert integration_db.get(InferenceAttempt, request_id).released_at is not None


def test_truncated_stream_keeps_reservation_and_capacity(authenticated_user, integration_db, backend):
    clock, install = backend
    stream = TimedStream([(12.0, _wire({"choices": [{"delta": {"content": "partial"}}]}))], clock)
    install(lambda request: httpx.Response(200, stream=stream))
    try:
        response = authenticated_user.post("/v1/inference/stream", json=inference_payload())
        assert response.status_code == 200 and stream.closed
        events = _events(response.text)
        assert [name for name, _ in events] == ["start", "delta", "error"]
        request_id = UUID(events[-1][1]["request_id"])
        event = integration_db.get(UsageEvent, request_id)
        assert event.error_code == "STREAM_INCOMPLETE"
        assert event.reserved_total_tokens == 148 and event.total_tokens is None
        assert event.time_to_first_token_ms == 2000
        assert integration_db.get(InferenceAttempt, request_id).released_at is None
    finally:
        assert recover_stopped_gateway() == 1


@pytest.mark.parametrize("spec_version, write_fails, confirms_idle", [
    ("2.3", False, True),
    ("2.4", False, True),
    ("2.4", True, True),
    ("2.4", False, False),
])
def test_client_disconnect_closes_upstream_before_confirming_idle(
    authenticated_user, integration_db, backend, monkeypatch, spec_version, write_fails, confirms_idle,
):
    clock, install = backend

    class UnfinishedStream(TimedStream):
        async def __aiter__(self):
            async for chunk in super().__aiter__():
                yield chunk
            await asyncio.Future()

    stream = UnfinishedStream([
        (12.0, _wire({"choices": [{"delta": {"content": "partial"}}]})),
    ], clock)
    probes = 0

    def handler(request):
        nonlocal probes
        if request.url.path == "/slots":
            assert request.url.params["autoload"] == "false"
            assert request.url.params["model"] == inference_payload()["model"]
            assert stream.closed
            with service.SessionLocal() as db:
                assert db.get(InferenceAttempt, request_id).released_at is None
            probes += 1
            return httpx.Response(200, json=[{"is_processing": not confirms_idle or probes == 1}])
        return httpx.Response(200, stream=stream)

    if not confirms_idle:
        monkeypatch.setattr(llamacpp, "IDLE_CONFIRMATION_TIMEOUT", 0.1)
    install(handler)
    cookie = authenticated_user.cookies.get("llm_session")
    scope = {
        "type": "http", "asgi": {"version": "3.0", "spec_version": spec_version},
        "http_version": "1.1", "method": "POST", "scheme": "http",
        "path": "/v1/inference/stream", "root_path": "", "query_string": b"",
        "headers": [
            (b"content-type", b"application/json"),
            (b"cookie", f"llm_session={cookie}".encode()),
        ],
    }
    request_id = None
    body_received = False
    disconnected = asyncio.Event()

    async def receive():
        nonlocal body_received
        if not body_received:
            body_received = True
            return {"type": "http.request", "body": json.dumps(inference_payload()).encode()}
        await disconnected.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        nonlocal request_id
        if message["type"] == "http.response.body":
            name, data = _events(message["body"].decode())[0]
            if name == "start":
                request_id = UUID(data["request_id"])
            if name == "delta":
                if write_fails:
                    raise OSError("Client disconnected")
                disconnected.set()
                await asyncio.Future()

    asyncio.run(asyncio.wait_for(app(scope, receive, send), timeout=3))
    assert stream.closed
    event = integration_db.get(UsageEvent, request_id)
    assert event.status == RequestStatus.FAILED and event.http_status == 499
    assert event.total_tokens is None
    assert event.time_to_first_token_ms == 2000
    if not confirms_idle:
        try:
            assert probes >= 1
            assert integration_db.get(InferenceAttempt, request_id).released_at is None
            assert authenticated_user.post("/v1/inference/stream", json=inference_payload()).status_code == 429
        finally:
            assert recover_stopped_gateway() == 1
        return
    assert probes == 2
    assert integration_db.get(InferenceAttempt, request_id).released_at is not None
    install(lambda request: httpx.Response(200, stream=TimedStream([
        (13.0, _wire({"choices": [], "usage": USAGE})),
        (14.0, _wire("[DONE]")),
    ], clock)))
    followup = authenticated_user.post("/v1/inference/stream", json=inference_payload())
    assert followup.status_code == 200
    assert _events(followup.text)[-1][0] == "complete"


@pytest.mark.parametrize("parameters", [{"top_k": -1}, {"top_k": True}, {"repeat_penalty": 0}])
def test_sampling_overrides_are_validated(authenticated_user, parameters):
    payload = {**inference_payload(), "parameters": parameters}
    assert authenticated_user.post("/v1/inference", json=payload).status_code == 422
