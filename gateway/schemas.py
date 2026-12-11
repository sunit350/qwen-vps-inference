from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, computed_field


class GenerationParameters(BaseModel):
    temperature: float = Field(default=0.2, ge=0.0, le=2.0)
    top_p: float = Field(default=1.0, gt=0.0, le=1.0)
    max_tokens: int = Field(default=256, ge=1, le=2048)
    seed: int | None = Field(default=None, ge=0)
    top_k: int | None = Field(default=None, strict=True, ge=0, le=2_147_483_647)
    repeat_penalty: float | None = Field(default=None, strict=True, gt=0, allow_inf_nan=False)


class InferenceRequest(BaseModel):
    provider: Literal["local"] = "local"
    model: str = Field(min_length=1)
    prompt: str = Field(min_length=1, max_length=10000)
    parameters: GenerationParameters = Field(
        default_factory=GenerationParameters
    )
    cache_prompt: bool | None = Field(default=None, exclude=True)
    json_output: bool = Field(default=False, exclude=True)


class OpenAIGenerationParameters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_tokens: int = Field(default=256, strict=True, ge=16, le=2048)
    reasoning_effort: Literal["none", "low", "medium"] = "none"


class OpenAIInferenceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: Literal["openai"]
    model: str = Field(min_length=1, max_length=200)
    prompt: str = Field(min_length=1, max_length=10000)
    parameters: OpenAIGenerationParameters = Field(default_factory=OpenAIGenerationParameters)


InferenceInput = InferenceRequest | OpenAIInferenceRequest


class TokenUsage(BaseModel):
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None


def is_valid_token_usage(input_tokens, output_tokens, total_tokens) -> bool:
    # PostgreSQL Integer is signed 32-bit.
    if any(
        type(value) is not int or not 0 <= value <= 2_147_483_647
        for value in (input_tokens, output_tokens, total_tokens)
    ):
        return False
    return input_tokens > 0 and total_tokens == input_tokens + output_tokens


class InferenceTelemetry(BaseModel):
    latency_scope: Literal["gateway_request", "provider_round_trip"] | None = None
    total_latency_ms: float | None = None
    tokens_per_second: float | None = None
    time_to_first_token_ms: float | None = None
    model_load_time_ms: float | None = None
    prompt_eval_ms: float | None = None
    decode_ms: float | None = None
    cached_input_tokens: int | None = None

    @computed_field
    @property
    def metric_sources(self) -> dict[str, str]:
        current = self.latency_scope is not None
        fields = {
            "total_latency_ms": "gateway_observed" if current else "legacy_unspecified",
            "tokens_per_second": "gateway_derived" if current else "legacy_unspecified",
            "time_to_first_token_ms": "gateway_observed" if current else "legacy_unspecified",
            "model_load_time_ms": "provider_reported" if current else "legacy_unspecified",
            "prompt_eval_ms": "provider_reported",
            "decode_ms": "provider_reported",
            "cached_input_tokens": "provider_reported",
        }
        return {
            field: source if getattr(self, field) is not None else "unavailable"
            for field, source in fields.items()
        }


class InferenceMetrics(InferenceTelemetry):
    total_latency_ms: float


class InferenceResponse(BaseModel):
    request_id: str
    provider: str
    model: str
    answer: str
    parameters: GenerationParameters | OpenAIGenerationParameters
    usage: TokenUsage
    metrics: InferenceMetrics


class OpenAIInferenceResponse(InferenceResponse):
    estimated_cost_usd: Decimal | None
    provider_status: Literal["completed", "incomplete"]
