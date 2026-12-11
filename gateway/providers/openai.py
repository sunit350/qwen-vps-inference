import re
import time
import uuid
from decimal import Decimal

import httpx
from pydantic import SecretStr

from gateway.schemas import (
    InferenceMetrics,
    OpenAIInferenceRequest,
    OpenAIInferenceResponse,
    TokenUsage,
    is_valid_token_usage,
)


OPENAI_PROVIDER = "openai"
OPENAI_MODEL = "gpt-6-luna"
OPENAI_ENDPOINT = "https://api.openai.com/v1/responses"
INPUT_USD_PER_MILLION = Decimal("0.10")
OUTPUT_USD_PER_MILLION = Decimal("0.50")
KEY_HEADER = "X-OpenAI-API-Key"
_KEY_PATTERN = re.compile(r"sk-[A-Za-z0-9_-]{1,509}")


class OpenAIError(Exception):
    def __init__(self, status: int, code: str, message: str, *, finished: bool):
        super().__init__(message)
        self.status = status
        self.code = code
        self.finished = finished


def parse_openai_key(values: list[str]) -> SecretStr | None:
    if len(values) != 1 or _KEY_PATTERN.fullmatch(values[0]) is None:
        return None
    return SecretStr(values[0])


def reserve_openai_input(prompt: str) -> int:
    # One token per UTF-8 byte plus a margin for the provider's text envelope.
    return len(prompt.encode("utf-8")) + 64


def _http_error(status: int) -> OpenAIError:
    if status in {401, 403}:
        return OpenAIError(502, "OPENAI_KEY_REJECTED", "OpenAI rejected the credential", finished=True)
    if status == 429:
        return OpenAIError(429, "OPENAI_RATE_LIMIT", "OpenAI rate limit or account quota reached", finished=True)
    if status in {400, 404, 413, 422}:
        return OpenAIError(502, "OPENAI_REQUEST_REJECTED", "OpenAI rejected the request", finished=True)
    if 300 <= status < 400:
        return OpenAIError(502, "OPENAI_REDIRECT", "Unexpected OpenAI redirect", finished=True)
    return OpenAIError(502, "OPENAI_UNAVAILABLE", "OpenAI service unavailable", finished=False)


def _parse_answer(result: dict) -> str:
    chunks = []
    for item in result["output"]:
        if item["type"] != "message" or item.get("role") != "assistant":
            continue
        for content in item["content"]:
            if content["type"] in {"output_text", "refusal"}:
                chunks.append(content["text" if content["type"] == "output_text" else "refusal"])
    return "".join(chunks)


class OpenAIProvider:
    async def generate(self, request: OpenAIInferenceRequest, key: SecretStr) -> OpenAIInferenceResponse:
        if request.model != OPENAI_MODEL:
            raise OpenAIError(400, "OPENAI_MODEL_UNSUPPORTED", "Unsupported OpenAI model", finished=True)

        started = time.perf_counter()
        try:
            async with httpx.AsyncClient(
                timeout=60.0, follow_redirects=False, trust_env=False,
            ) as client:
                response = await client.post(
                    OPENAI_ENDPOINT,
                    headers={"Authorization": f"Bearer {key.get_secret_value()}"},
                    json={
                        "model": OPENAI_MODEL,
                        "input": request.prompt,
                        "max_output_tokens": request.parameters.max_tokens,
                        "reasoning": {"effort": request.parameters.reasoning_effort},
                        "store": False,
                        "stream": False,
                        "background": False,
                        "service_tier": "default",
                    },
                )
        except httpx.TimeoutException as error:
            raise OpenAIError(
                504, "OPENAI_TIMEOUT", "OpenAI request timed out",
                finished=isinstance(error, (httpx.ConnectTimeout, httpx.PoolTimeout)),
            ) from None
        except httpx.HTTPError as error:
            raise OpenAIError(
                502, "OPENAI_TRANSPORT", "OpenAI service unavailable",
                finished=isinstance(error, httpx.ConnectError),
            ) from None

        if not response.is_success:
            raise _http_error(response.status_code)

        latency_ms = (time.perf_counter() - started) * 1000
        try:
            result = response.json()
            status = result["status"]
            if status not in {"completed", "incomplete"}:
                raise OpenAIError(
                    502, "OPENAI_RESPONSE_STATUS", "OpenAI did not complete the request",
                    finished=status in {"failed", "cancelled"},
                )
            if not isinstance(result["output"], list):
                raise ValueError
            answer = _parse_answer(result)
            if (not answer and status == "completed") or key.get_secret_value() in answer:
                raise ValueError
        except (ValueError, KeyError, TypeError):
            raise OpenAIError(
                502, "OPENAI_RESPONSE_INVALID", "Invalid OpenAI response", finished=True,
            ) from None

        raw_usage = result.get("usage")
        usage = TokenUsage()
        cost = None
        if isinstance(raw_usage, dict):
            input_tokens = raw_usage.get("input_tokens")
            output_tokens = raw_usage.get("output_tokens")
            total_tokens = raw_usage.get("total_tokens")
            if is_valid_token_usage(input_tokens, output_tokens, total_tokens):
                usage = TokenUsage(input_tokens=input_tokens, output_tokens=output_tokens, total_tokens=total_tokens)
                cost = (
                    (input_tokens * INPUT_USD_PER_MILLION + output_tokens * OUTPUT_USD_PER_MILLION)
                    / 1_000_000
                ).quantize(Decimal("0.00000001"))

        throughput = None
        if usage.output_tokens is not None and latency_ms > 0:
            throughput = round(usage.output_tokens / (latency_ms / 1000), 2)

        return OpenAIInferenceResponse(
            request_id=str(uuid.uuid4()),
            provider=OPENAI_PROVIDER,
            model=OPENAI_MODEL,
            answer=answer,
            parameters=request.parameters,
            usage=usage,
            metrics=InferenceMetrics(
                total_latency_ms=round(latency_ms, 2), tokens_per_second=throughput,
            ),
            estimated_cost_usd=cost,
            provider_status=status,
        )
