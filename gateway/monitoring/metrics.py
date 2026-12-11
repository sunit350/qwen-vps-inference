import time
from math import isfinite

from prometheus_client import Counter, Histogram


HTTP_REQUESTS = Counter(
    "gateway_http_requests", "Completed gateway HTTP requests.",
    ("operation", "status_class"),
)
HTTP_DURATION = Histogram(
    "gateway_http_request_duration_seconds", "Gateway HTTP handling time, including stream delivery.",
    ("operation", "status_class"),
)
INFERENCE_EVENTS = Counter(
    "gateway_inference_events", "Billable usage events finalized by this worker.",
    ("provider", "outcome"),
)
INFERENCE_RESERVATIONS = Counter(
    "gateway_inference_reserved_tokens", "Tokens reserved at billable admission.",
    ("provider",),
)
INFERENCE_TOKENS = Counter(
    "gateway_inference_reported_tokens", "Validated provider token usage on successful inference.",
    ("provider", "direction"),
)
INFERENCE_CACHED = Counter(
    "gateway_inference_reported_cached_input_tokens", "Validated cached input tokens reported by providers.",
    ("provider",),
)
INFERENCE_DURATION = Histogram(
    "gateway_inference_duration_seconds", "Gateway-observed inference elapsed time on finalized usage.",
    ("provider", "outcome"),
    buckets=(.05, .1, .25, .5, 1, 2, 5, 10, 30, 60, 120, 300),
)
INFERENCE_TTFT = Histogram(
    "gateway_inference_ttft_seconds", "Observed time to first visible streamed text.",
    ("provider", "outcome"),
    buckets=(.05, .1, .25, .5, 1, 2, 5, 10, 30, 60, 120, 300),
)

_OPERATIONS = {
    "/health": "health", "/v1/inference": "inference", "/v1/inference/stream": "stream",
    "/chat": "chat", "/models": "model_catalog", "/auth/login": "login",
    "/experiments/{experiment_id}/run": "experiment_run",
}


def provider_label(provider: str) -> str:
    return provider if provider in ("local", "openai") else "other"


def _observe(histogram, provider, outcome, milliseconds):
    if type(milliseconds) in (int, float) and 0 <= milliseconds and isfinite(milliseconds):
        histogram.labels(provider, outcome).observe(milliseconds / 1000)


def record_finalized(provider, outcome, latency_ms, ttft_ms):
    provider = provider_label(provider)
    INFERENCE_EVENTS.labels(provider, outcome).inc()
    _observe(INFERENCE_DURATION, provider, outcome, latency_ms)
    _observe(INFERENCE_TTFT, provider, outcome, ttft_ms)


class GatewayMetricsMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] == "/internal/metrics":
            await self.app(scope, receive, send)
            return

        started = time.perf_counter()
        status_class = "aborted"

        async def capture_status(message):
            nonlocal status_class
            if message["type"] == "http.response.start":
                status_class = f'{message["status"] // 100}xx'
            await send(message)

        try:
            await self.app(scope, receive, capture_status)
        except Exception:
            if status_class == "aborted":
                status_class = "5xx"
            raise
        finally:
            route = getattr(scope.get("route"), "path", "")
            operation = _OPERATIONS.get(route, "other")
            HTTP_REQUESTS.labels(operation, status_class).inc()
            HTTP_DURATION.labels(operation, status_class).observe(time.perf_counter() - started)
