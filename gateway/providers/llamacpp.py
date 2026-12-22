import json
import os
import uuid
import time
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import AsyncExitStack

import anyio
import httpx

from gateway.providers.telemetry import (
    read_cache_count, read_cached_tokens, read_duration, read_token_usage,
)
from gateway.schemas import (
    InferenceRequest,
    InferenceResponse,
    InferenceMetrics,
)

IDLE_CONFIRMATION_TIMEOUT = 10


class IncompleteCompletionStream(RuntimeError):
    """The upstream response did not confirm that generation finished."""


async def _sse_data(response: httpx.Response) -> AsyncIterator[str]:
    lines = []
    length = 0
    async for line in response.aiter_lines():
        if not line:
            if lines:
                yield "\n".join(lines)
                lines.clear()
                length = 0
        elif line.startswith("data:"):
            part = line.removeprefix("data:").removeprefix(" ")
            length += len(part) + 1
            if length > 262_144:
                raise IncompleteCompletionStream("Oversized completion event")
            lines.append(part)


class LlamaCppProvider:
    def __init__(self):
        self.base_url = os.getenv(
            "LLAMA_URL",
            "http://127.0.0.1:8080",
        )

    def _model_inventory(self, route: str) -> list:
        with httpx.Client(timeout=10.0, follow_redirects=False, trust_env=False) as client:
            with client.stream("GET", f"{self.base_url.rstrip('/')}{route}") as response:
                response.raise_for_status()
                body = bytearray()
                for chunk in response.iter_bytes(chunk_size=65536):
                    if len(body) + len(chunk) > 1024 * 1024:
                        raise ValueError("Model discovery response exceeds 1 MiB")
                    body.extend(chunk)

        payload = json.loads(body)
        entries = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(entries, list) or len(entries) > 1000:
            raise ValueError("Invalid model discovery response")
        return entries

    def list_model_ids(self) -> set[str]:
        model_ids = set()
        for entry in self._model_inventory("/v1/models"):
            model_id = entry.get("id") if isinstance(entry, dict) else None
            if (
                not isinstance(model_id, str)
                or not 1 <= len(model_id) <= 200
                or model_id != model_id.strip()
                or not model_id.isprintable()
            ):
                raise ValueError("Invalid model ID in discovery response")
            model_ids.add(model_id)
        return model_ids

    def model_resources(self) -> dict[str, dict]:
        resources = {}
        for entry in self._model_inventory("/models"):
            if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
                raise ValueError("Invalid model inventory entry")
            status = entry.get("status")
            state = status.get("value") if isinstance(status, dict) else None
            memory = entry.get("memory")
            effective = memory.get("effective") if isinstance(memory, dict) else None
            devices = effective.get("devices") if isinstance(effective, dict) else None
            host_bytes = None
            if state == "loaded" and isinstance(devices, list):
                host = [device for device in devices if isinstance(device, dict) and (
                    device.get("kind") == "host" or
                    (device.get("kind") == "buffer_type" and device.get("name") == "CPU_REPACK")
                )]
                components = [device.get(field) for device in host for field in ("model", "context", "compute")]
                if components and all(type(value) is int and value >= 0 for value in components):
                    host_bytes = sum(components)
            resources[entry["id"]] = {
                "status": state if state in ("loaded", "loading", "unloaded", "sleeping", "unloading") else "unavailable",
                "allocated_host_bytes": host_bytes,
            }
        return resources

    async def count_input_tokens(
        self,
        request: InferenceRequest,
        ) -> int:

            template_payload = {
                "model": request.model,
                "messages": [
                    {
                        "role": "user",
                        "content": request.prompt,
                    }
                ],
                "chat_template_kwargs": {
                    "enable_thinking": False,
                },
                "add_generation_prompt": True,
            }

            async with httpx.AsyncClient(
                timeout=300.0
            ) as client:

                template_response = await client.post(
                    f"{self.base_url}/apply-template",
                    json=template_payload,
                )

                template_response.raise_for_status()

                template_data = template_response.json()

                formatted_prompt = (
                    template_data.get("prompt") if isinstance(template_data, dict) else None
                )

                if (
                    not isinstance(formatted_prompt, str)
                    or not formatted_prompt
                ):
                    raise ValueError(
                        "Invalid chat template response"
                    )

                tokenize_payload = {
                    "model": request.model,
                    "content": formatted_prompt,
                    "add_special": True,
                    "parse_special": True,
                }

                tokenize_response = await client.post(
                    f"{self.base_url}/tokenize",
                    json=tokenize_payload,
                )

                tokenize_response.raise_for_status()

                tokenize_data = tokenize_response.json()

                tokens = tokenize_data.get("tokens") if isinstance(tokenize_data, dict) else None

                if (
                    not isinstance(tokens, list)
                    or not tokens
                    or any(
                        type(token) is not int or token < 0
                        for token in tokens
                    )
                ):
                    raise ValueError(
                        "Invalid tokenization response"
                    )

                return len(tokens)

    def _completion_payload(self, request: InferenceRequest) -> dict:
        payload = {
            "model": request.model,
            "messages": [
                {
                    "role": "user",
                    "content": request.prompt,
                }
            ],
            "temperature": request.parameters.temperature,
            "top_p": request.parameters.top_p,
            "max_tokens": request.parameters.max_tokens,
            "chat_template_kwargs": {
                "enable_thinking": False
            },
        }

        for parameter in ("seed", "top_k", "repeat_penalty"):
            value = getattr(request.parameters, parameter)
            if value is not None:
                payload[parameter] = value
        if request.cache_prompt is not None:
            payload["cache_prompt"] = request.cache_prompt
        if request.json_output:
            payload["response_format"] = {"type": "json_object"}
        return payload

    async def wait_for_idle_slots(self, model: str) -> bool:
        # The gateway still holds the attempt while polling. Never autoload a
        # model or treat an unavailable or malformed response as proof of idleness.
        with anyio.move_on_after(IDLE_CONFIRMATION_TIMEOUT):
            async with httpx.AsyncClient(timeout=2, trust_env=False) as client:
                while True:
                    try:
                        response = await client.get(
                            f"{self.base_url.rstrip('/')}/slots",
                            params={"model": model, "autoload": "false"},
                        )
                        response.raise_for_status()
                        slots = response.json()
                        if isinstance(slots, list) and slots and all(
                            isinstance(slot, dict) and slot.get("is_processing") is False
                            for slot in slots
                        ):
                            return True
                    except (httpx.HTTPError, ValueError):
                        pass
                    await anyio.sleep(0.2)
        return False

    async def generate(self, request: InferenceRequest) -> InferenceResponse:
        started = time.perf_counter()
        async with httpx.AsyncClient(timeout=300.0) as client:
            response = await client.post(
                f"{self.base_url}/v1/chat/completions",
                json=self._completion_payload(request),
            )
            response.raise_for_status()
            result = response.json()

        try:
            answer = result["choices"][0]["message"].get("content", "")
        except (AttributeError, IndexError, KeyError, TypeError) as error:
            raise ValueError("Invalid completion response") from error

        return self._completion_response(request, answer, result, started)

    async def stream(self, request: InferenceRequest) -> AsyncGenerator[str | InferenceResponse, None]:
        payload = self._completion_payload(request)
        payload.update(stream=True, stream_options={"include_usage": True})
        started = time.perf_counter()
        telemetry = {}
        finished = False
        connections = AsyncExitStack()
        try:
            client = await connections.enter_async_context(httpx.AsyncClient(timeout=300.0))
            response = await connections.enter_async_context(client.stream(
                "POST", f"{self.base_url}/v1/chat/completions", json=payload,
            ))
            response.raise_for_status()
            async for data in _sse_data(response):
                if data == "[DONE]":
                    finished = True
                    break
                try:
                    chunk = json.loads(data)
                    if not isinstance(chunk, dict) or "error" in chunk:
                        raise ValueError
                    for key in ("usage", "timings"):
                        if isinstance(chunk.get(key), dict):
                            telemetry[key] = chunk[key]
                    choices = chunk.get("choices", [])
                    delta = choices[0].get("delta", {}).get("content") if choices else None
                    if delta is not None and not isinstance(delta, str):
                        raise ValueError
                except (ValueError, KeyError, TypeError, AttributeError) as error:
                    raise IncompleteCompletionStream("Invalid completion event") from error
                if delta:
                    yield delta
        finally:
            with anyio.CancelScope(shield=True):
                await connections.aclose()

        if not finished:
            raise IncompleteCompletionStream("Completion stream ended before its terminal event")
        yield self._completion_response(request, "", telemetry, started)

    def _completion_response(
        self, request: InferenceRequest, answer: str, result: dict, started: float,
    ) -> InferenceResponse:
        total_latency_ms = (time.perf_counter() - started) * 1000
        usage_data = result.get("usage")
        usage = read_token_usage(usage_data, "prompt_tokens", "completion_tokens")
        timings = result.get("timings")
        cached = read_cached_tokens(usage_data, "prompt_tokens_details", usage.input_tokens)
        if cached is None and isinstance(timings, dict):
            cached = read_cache_count(timings.get("cache_n"), usage.input_tokens)
        tokens_per_second = None

        if usage.output_tokens is not None and total_latency_ms > 0:
            tokens_per_second = (
                usage.output_tokens / (total_latency_ms / 1000)
            )

        return InferenceResponse(
            request_id=str(uuid.uuid4()),
            provider="local",
            model=request.model,
            answer=answer,
            parameters=request.parameters,
            usage=usage,
            metrics=InferenceMetrics(
                latency_scope="provider_round_trip",
                total_latency_ms=round(total_latency_ms, 2),
                tokens_per_second=(
                    round(tokens_per_second, 2)
                    if tokens_per_second is not None
                    else None
                ),
                prompt_eval_ms=read_duration(timings, "prompt_ms"),
                decode_ms=read_duration(timings, "predicted_ms"),
                cached_input_tokens=cached,
            ),
        )
