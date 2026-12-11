import uuid
from datetime import datetime

from pydantic import BaseModel,Field, ConfigDict


class AdminUserResponse(BaseModel):
    user_id: uuid.UUID
    email: str
    full_name: str
    role: str
    status: str
    created_at: datetime
    approved_at: datetime | None = None
    last_login_at: datetime | None = None


class AdminUserListResponse(BaseModel):
    total: int
    limit: int
    offset: int
    users: list[AdminUserResponse]


class AuditEntry(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    admin_id: uuid.UUID
    target_user_id: uuid.UUID | None
    resource_provider: str | None
    resource_model_id: str | None
    action: str
    previous_values: dict | None
    new_values: dict | None
    reason: str | None
    created_at: datetime


class AuditPage(BaseModel):
    items: list[AuditEntry]
    next_offset: int | None

class AdminActionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str | None = Field(
        default=None,
        max_length=500,
    )


class AdminActionResponse(BaseModel):
    message: str
    user: AdminUserResponse

class UserLimitsResponse(BaseModel):
    user_id: uuid.UUID
    daily_request_limit: int
    monthly_request_limit: int
    daily_token_limit: int
    monthly_token_limit: int
    requests_per_minute: int
    max_concurrent_requests: int
    max_output_tokens: int
    allowed_models: list[str]
    allow_external_providers: bool
    openai_allowed_models: list[str]
    openai_daily_request_limit: int
    openai_monthly_request_limit: int
    openai_daily_token_limit: int
    openai_monthly_token_limit: int
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class UserLimitsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    daily_request_limit: int | None = Field(
        default=None, ge=0, le=2147483647
    )
    monthly_request_limit: int | None = Field(
        default=None, ge=0, le=2147483647
    )
    daily_token_limit: int | None = Field(
        default=None, ge=0, le=2147483647
    )
    monthly_token_limit: int | None = Field(
        default=None, ge=0, le=2147483647
    )
    requests_per_minute: int | None = Field(
        default=None, ge=0, le=2147483647
    )
    max_concurrent_requests: int | None = Field(
        default=None, ge=0, le=2147483647
    )
    max_output_tokens: int | None = Field(
        default=None, ge=1, le=2048
    )
    allowed_models: list[str] | None = None
    allow_external_providers: bool | None = None
    openai_allowed_models: list[str] | None = None
    openai_daily_request_limit: int | None = Field(default=None, ge=0, le=2147483647)
    openai_monthly_request_limit: int | None = Field(default=None, ge=0, le=2147483647)
    openai_daily_token_limit: int | None = Field(default=None, ge=0, le=2147483647)
    openai_monthly_token_limit: int | None = Field(default=None, ge=0, le=2147483647)
    reason: str | None = Field(
        default=None, max_length=500
    )
