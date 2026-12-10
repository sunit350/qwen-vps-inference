import uuid
from datetime import datetime

from pydantic import BaseModel, Field, ConfigDict


class APIKeyCreate(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
    )

    name: str = Field(
        min_length=1,
        max_length=100,
    )

    expires_in_days: int | None = Field(
        default=90,
        ge=1,
        le=365,
    )


class APIKeyResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    key_prefix: str
    is_active: bool
    created_at: datetime
    last_used_at: datetime | None = None
    expires_at: datetime | None = None
    revoked_at: datetime | None = None


class APIKeyCreatedResponse(APIKeyResponse):
    api_key: str


class APIKeyListResponse(BaseModel):
    total: int
    keys: list[APIKeyResponse]