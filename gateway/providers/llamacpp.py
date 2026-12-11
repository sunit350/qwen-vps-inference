import json
import os
import uuid
import time
import httpx

from gateway.schemas import (
    InferenceRequest,
    InferenceResponse,
    InferenceMetrics,
    TokenUsage,
    is_valid_token_usage,
)


class LlamaCppProvider:
    def __init__(self):
        self.base_url = os.getenv(
            "LLAMA_URL",
            "http://127.0.0.1:8080",
        )

    def list_model_ids(self) -> set[str]:
        with httpx.Client(timeout=10.0, follow_redirects=False, trust_env=False) as client:
            with client.stream("GET", f"{self.base_url.rstrip('/')}/v1/models") as response:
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

        model_ids = set()
        for entry in entries:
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

        try:
            answer = result["choices"][0]["message"].get("content", "")
        except (AttributeError, IndexError, KeyError, TypeError) as error:
            raise ValueError("Invalid completion response") from error

        total_latency_ms = (
            time.perf_counter() - start_time
        ) * 1000

        usage_data = result.get("usage")
        usage = TokenUsage()
        if isinstance(usage_data, dict):
            input_tokens = usage_data.get("prompt_tokens")
            output_tokens = usage_data.get("completion_tokens")
            total_tokens = usage_data.get("total_tokens")
            if is_valid_token_usage(input_tokens, output_tokens, total_tokens):
                usage = TokenUsage(
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    total_tokens=total_tokens,
                )

        tokens_per_second = None

        if usage.output_tokens is not None and total_latency_ms > 0:
            tokens_per_second = (
                usage.output_tokens / (total_latency_ms / 1000)
            )

        return InferenceResponse(
            request_id=request_id,
            provider="local",
            model=request.model,
            answer=answer,
            parameters=request.parameters,
            usage=usage,
            metrics=InferenceMetrics(
                total_latency_ms=round(total_latency_ms, 2),
                tokens_per_second=(
                    round(tokens_per_second, 2)
                    if tokens_per_second is not None
                    else None
                ),
            ),
        )
