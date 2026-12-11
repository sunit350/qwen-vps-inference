from itertools import product
from math import prod
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, StrictFloat, StrictInt, model_validator

from gateway.schemas import GenerationParameters


CacheMode = Literal["default", "cold", "warm"]
Parameter = Literal["temperature", "top_p", "top_k", "repeat_penalty", "seed", "max_tokens"]
Axis = Annotated[list[StrictInt | StrictFloat], Field(min_length=1, max_length=4)]
ModelID = Annotated[str, Field(min_length=1, max_length=200)]
MAX_TRIALS = 16


class ExperimentParameters(GenerationParameters):
    model_config = ConfigDict(extra="forbid")

    seed: int | None = Field(default=42, ge=0, le=2_147_483_647, strict=True)
    max_tokens: int = Field(default=128, ge=1, le=2048, strict=True)


class ExperimentPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    models: list[ModelID] = Field(min_length=1, max_length=4)
    parameters: ExperimentParameters = Field(default_factory=ExperimentParameters)
    sweep: dict[Parameter, Axis] = Field(default_factory=dict)
    repeats: int = Field(default=1, ge=1, le=4, strict=True)
    cache_modes: list[CacheMode] = Field(default_factory=lambda: ["default"], min_length=1, max_length=3)
    evaluation: Literal["none", "exact", "contains", "json_object"] = "none"
    json_output: bool = False
    max_total_tokens: int = Field(default=8192, ge=1, le=32768, strict=True)
    timeout_seconds: int = Field(default=120, ge=1, le=300, strict=True)

    @model_validator(mode="after")
    def validate_plan(self):
        if len(set(self.models)) != len(self.models) or len(set(self.cache_modes)) != len(self.cache_modes):
            raise ValueError("Models and cache modes must be unique")
        for values in self.sweep.values():
            if len(set(values)) != len(values):
                raise ValueError("Each sweep axis must contain unique values")
        cache_runs = len(self.cache_modes) + int("warm" in self.cache_modes)
        size = len(self.models) * self.repeats * cache_runs * prod(map(len, self.sweep.values()))
        if size > MAX_TRIALS:
            raise ValueError(f"An experiment can schedule at most {MAX_TRIALS} trials including warmups")
        outputs = sum(params.max_tokens for params in self.variants())
        if outputs * len(self.models) * self.repeats * cache_runs > self.max_total_tokens:
            raise ValueError("Experiment budget must cover planned output allowances")
        return self

    def variants(self):
        axes = sorted(self.sweep)
        for values in product(*(self.sweep[name] for name in axes)):
            yield ExperimentParameters.model_validate({
                **self.parameters.model_dump(), **dict(zip(axes, values)),
            })

    def expand(self) -> list[dict]:
        return [
            {
                "request_id": str(uuid4()), "model": model, "variant": variant,
                "parameters": params.model_dump(), "repeat": repeat, "cache_mode": mode,
                "warmup": warmup, "status": "pending", "quality_passed": None,
            }
            for model in self.models
            for variant, params in enumerate(self.variants(), 1)
            for repeat in range(1, self.repeats + 1)
            for mode in self.cache_modes
            for warmup in ((True, False) if mode == "warm" else (False,))
        ]


class ExperimentInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prompt: str = Field(min_length=1, max_length=10000)
    expected: str | None = Field(default=None, min_length=1, max_length=4000)
