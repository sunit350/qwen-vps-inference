from datetime import datetime
from decimal import Decimal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from database.models import RequestStatus
from gateway.schemas import TokenUsage


class UsageFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start: AwareDatetime | None = None
    end: AwareDatetime | None = None
    provider: str | None = Field(default=None, min_length=1, max_length=50)
    model: str | None = Field(default=None, min_length=1, max_length=200)
    api_key_id: UUID | None = None
    status: RequestStatus | None = None

    @model_validator(mode="after")
    def validate_time_range(self):
        if self.start is not None and self.end is not None and self.start >= self.end:
            raise ValueError("start must be earlier than end")
        return self


class HistoryFilters(UsageFilters):
    limit: int = Field(default=50, ge=1, le=100)
    cursor: str | None = Field(default=None, min_length=1, max_length=100)


class AdminHistoryFilters(HistoryFilters):
    user_id: UUID | None = None


class StatisticsFilters(UsageFilters):
    group_limit: int = Field(default=50, ge=1, le=100)
    model_offset: int = Field(default=0, ge=0, le=2_147_483_647)
    key_offset: int = Field(default=0, ge=0, le=2_147_483_647)


class AdminStatisticsFilters(StatisticsFilters):
    user_id: UUID | None = None


class RequestRecord(BaseModel):
    request_id: UUID
    user_id: UUID
    api_key_id: UUID | None
    provider: str
    model: str
    status: RequestStatus
    http_status: int | None
    error_code: str | None
    started_at: datetime
    completed_at: datetime | None
    actual_usage: TokenUsage | None
    reservation: TokenUsage | None
    charged_tokens: int | None
    total_latency_ms: float | None
    tokens_per_second: float | None
    time_to_first_token_ms: float | None
    model_load_time_ms: float | None
    estimated_cost_usd: Decimal | None


class RequestHistory(BaseModel):
    items: list[RequestRecord]
    next_cursor: str | None


class UsageSummary(BaseModel):
    requests: int
    running: int
    succeeded: int
    failed: int
    actual_usage_requests: int
    actual_input_tokens: int | None
    actual_output_tokens: int | None
    actual_total_tokens: int | None
    reserved_total_tokens: int | None
    charged_tokens: int | None
    unknown_charge_requests: int
    known_charged_tokens: int
    average_latency_ms: float | None
    latency_samples: int
    average_tokens_per_second: float | None
    throughput_samples: int
    estimated_cost_usd: Decimal | None
    cost_samples: int


class ModelStatistics(BaseModel):
    provider: str
    model: str
    summary: UsageSummary


class KeyStatistics(BaseModel):
    api_key_id: UUID | None
    summary: UsageSummary


class QuotaCounter(BaseModel):
    limit: int
    used: int | None
    remaining: int | None


class QuotaWindow(BaseModel):
    start: datetime
    resets_at: datetime
    requests: QuotaCounter
    tokens: QuotaCounter


class ProviderQuotaSnapshot(BaseModel):
    daily: QuotaWindow
    monthly: QuotaWindow


class QuotaSnapshot(BaseModel):
    daily: QuotaWindow
    monthly: QuotaWindow
    rolling_requests: QuotaCounter
    concurrent_requests: QuotaCounter
    max_output_tokens: int
    openai: ProviderQuotaSnapshot


class UsageStatistics(BaseModel):
    as_of: datetime
    summary: UsageSummary
    by_model: list[ModelStatistics]
    by_api_key: list[KeyStatistics]
    more_models: bool
    more_api_keys: bool
    quotas: QuotaSnapshot | None
