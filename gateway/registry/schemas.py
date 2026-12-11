from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class ModelInfo(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    provider: str
    model_id: str
    task_alias: str | None
    context_tokens: int | None
    max_output_tokens: int | None


class RegistryEntry(ModelInfo):
    enabled: bool
    available: bool
    last_synced_at: datetime | None


class RegistryUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    enabled: bool | None = None
    context_tokens: int | None = Field(default=None, ge=2, le=2048)
    max_output_tokens: int | None = Field(default=None, ge=1, le=2047)


class ModelCatalog(BaseModel):
    available_tasks: dict[str, str]
    models: list[ModelInfo]
