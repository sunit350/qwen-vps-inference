import os
import time
import uuid

import httpx

from gateway.schemas import (
    InferenceRequest,
    InferenceResponse,
    InferenceMetrics,
    TokenUsage,
)


class LlamaCppProvider:
    def __init__(self):
        self.base_url = os.getenv(
            "LLAMA_URL",
            "http://127.0.0.1:8080",
        )

    async def generate(
        self,
        request: InferenceRequest,
    ) -> InferenceResponse:

        request_id = str(uuid.uuid4())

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

        if request.parameters.seed is not None:
            payload["seed"] = request.parameters.seed

        start_time = time.perf_counter()

        async with httpx.AsyncClient(timeout=300.0) as client:
            response = await client.post(
                f"{self.base_url}/v1/chat/completions",
                json=payload,
            )
            response.raise_for_status()
            result = response.json()

        total_latency_ms = (
            time.perf_counter() - start_time
        ) * 1000

        usage_data = result.get("usage", {})

        input_tokens = usage_data.get("prompt_tokens")
        output_tokens = usage_data.get("completion_tokens")
        total_tokens = usage_data.get("total_tokens")

        tokens_per_second = None

        if output_tokens is not None and total_latency_ms > 0:
            tokens_per_second = (
                output_tokens / (total_latency_ms / 1000)
            )

        return InferenceResponse(
            request_id=request_id,
            provider="local",
            model=request.model,
            answer=result["choices"][0]["message"].get(
                "content", ""
            ),
            parameters=request.parameters,
            usage=TokenUsage(
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                total_tokens=total_tokens,
            ),
            metrics=InferenceMetrics(
                total_latency_ms=round(total_latency_ms, 2),
                tokens_per_second=(
                    round(tokens_per_second, 2)
                    if tokens_per_second is not None
                    else None
                ),
            ),
        )