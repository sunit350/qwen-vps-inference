import uuid
from datetime import datetime
from decimal import Decimal
from enum import Enum

from sqlalchemy import (
    String,
    DateTime,
    Integer,
    Float,
    Numeric,
    ForeignKey,
    Index,
    Enum as SQLEnum,
    Uuid,CheckConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from database.connection import Base


class RequestStatus(str, Enum):
    RUNNING = "running"
    SUCCESS = "success"
    FAILED = "failed"


class UsageEvent(Base):
    __tablename__ = "usage_events"

    __table_args__ = (
        CheckConstraint(
            "reserved_input_tokens >= 0",
            name="ck_usage_reserved_input_tokens",
        ),
        CheckConstraint(
            "reserved_output_tokens >= 0",
            name="ck_usage_reserved_output_tokens",
        ),
        CheckConstraint(
            "reserved_total_tokens >= 0",
            name="ck_usage_reserved_total_tokens",
        ),
        CheckConstraint(
            "reserved_total_tokens = "
            "reserved_input_tokens + reserved_output_tokens",
            name="ck_usage_reservation_total",
        ),
        Index(
            "ix_usage_user_started",
            "user_id",
            "started_at",
            "request_id",
        ),
        Index(
            "ix_usage_started_request",
            "started_at",
            "request_id",
        ),
        Index(
            "ix_usage_model_started",
            "model",
            "started_at",
        ),
        Index(
            "ix_usage_key_started",
            "api_key_id",
            "started_at",
        ),
    )

    request_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        primary_key=True,
        default=uuid.uuid4,
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )

    api_key_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid,
        ForeignKey("api_keys.id", ondelete="RESTRICT"),
        nullable=True,
    )

    provider: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
    )

    model: Mapped[str] = mapped_column(
        String(200),
        nullable=False,
    )

    parameters: Mapped[dict] = mapped_column(
        JSONB,
        default=dict,
        nullable=False,
    )

    reserved_input_tokens: Mapped[int] = mapped_column(
        Integer,
        default=0,
        server_default="0",
        nullable=False,
    )

    reserved_output_tokens: Mapped[int] = mapped_column(
        Integer,
        default=0,
        server_default="0",
        nullable=False,
    )

    reserved_total_tokens: Mapped[int] = mapped_column(
        Integer,
        default=0,
        server_default="0",
        nullable=False,
    )


    input_tokens: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
    )

    output_tokens: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
    )

    total_tokens: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
    )

    total_latency_ms: Mapped[float | None] = mapped_column(
        Float,
        nullable=True,
    )

    tokens_per_second: Mapped[float | None] = mapped_column(
        Float,
        nullable=True,
    )

    time_to_first_token_ms: Mapped[float | None] = mapped_column(
        Float,
        nullable=True,
    )

    model_load_time_ms: Mapped[float | None] = mapped_column(
        Float,
        nullable=True,
    )
    latency_scope: Mapped[str | None] = mapped_column(String(32))
    prompt_eval_ms: Mapped[float | None] = mapped_column(Float)
    decode_ms: Mapped[float | None] = mapped_column(Float)
    cached_input_tokens: Mapped[int | None] = mapped_column(Integer)

    estimated_cost_usd: Mapped[Decimal | None] = mapped_column(
        Numeric(16, 8),
        nullable=True,
    )

    status: Mapped[RequestStatus] = mapped_column(
        SQLEnum(RequestStatus, name="request_status"),
        default=RequestStatus.RUNNING,
        server_default="RUNNING",
        nullable=False,
    )

    http_status: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
    )

    error_code: Mapped[str | None] = mapped_column(
        String(100),
        nullable=True,
    )

    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
