import uuid
from datetime import datetime

from sqlalchemy import (
    Integer,
    Boolean,
    DateTime,
    ForeignKey,
    CheckConstraint,
    Uuid,
    func,
    false,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from database.connection import Base


DEFAULT_MODELS = [
    "qwen3-0.6b-q4_k_m",
    "qwen3-1.7b-q4_k_m",
    "qwen2.5-coder-1.5b-q4_k_m",
    "deepseek-r1-distill-qwen-1.5b-q4_k_m",
]


class UserLimit(Base):
    __tablename__ = "user_limits"

    __table_args__ = (
        CheckConstraint(
            "daily_request_limit >= 0",
            name="ck_daily_requests",
        ),
        CheckConstraint(
            "monthly_request_limit >= 0",
            name="ck_monthly_requests",
        ),
        CheckConstraint(
            "daily_token_limit >= 0",
            name="ck_daily_tokens",
        ),
        CheckConstraint(
            "monthly_token_limit >= 0",
            name="ck_monthly_tokens",
        ),
        CheckConstraint(
            "requests_per_minute >= 0",
            name="ck_requests_per_minute",
        ),
        CheckConstraint(
            "max_concurrent_requests >= 0",
            name="ck_concurrent_requests",
        ),
        CheckConstraint(
            "max_output_tokens >= 1",
            name="ck_max_output_tokens",
        ),
        CheckConstraint(
            "openai_daily_request_limit >= 0 AND openai_monthly_request_limit >= 0 "
            "AND openai_daily_token_limit >= 0 AND openai_monthly_token_limit >= 0",
            name="ck_openai_quotas_nonnegative",
        ),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("users.id", ondelete="RESTRICT"),
        primary_key=True,
    )

    daily_request_limit: Mapped[int] = mapped_column(
        Integer,
        default=100,
        server_default="100",
        nullable=False,
    )

    monthly_request_limit: Mapped[int] = mapped_column(
        Integer,
        default=1000,
        server_default="1000",
        nullable=False,
    )

    daily_token_limit: Mapped[int] = mapped_column(
        Integer,
        default=20000,
        server_default="20000",
        nullable=False,
    )

    monthly_token_limit: Mapped[int] = mapped_column(
        Integer,
        default=200000,
        server_default="200000",
        nullable=False,
    )

    requests_per_minute: Mapped[int] = mapped_column(
        Integer,
        default=5,
        server_default="5",
        nullable=False,
    )

    max_concurrent_requests: Mapped[int] = mapped_column(
        Integer,
        default=1,
        server_default="1",
        nullable=False,
    )

    max_output_tokens: Mapped[int] = mapped_column(
        Integer,
        default=512,
        server_default="512",
        nullable=False,
    )

    allowed_models: Mapped[list[str]] = mapped_column(
        JSONB,
        default=lambda: DEFAULT_MODELS.copy(),
        nullable=False,
    )

    allow_external_providers: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default=false(),
        nullable=False,
    )
    openai_allowed_models: Mapped[list[str]] = mapped_column(
        JSONB, default=list, server_default=text("'[]'::jsonb"),
    )
    openai_daily_request_limit: Mapped[int] = mapped_column(Integer, server_default="20")
    openai_monthly_request_limit: Mapped[int] = mapped_column(Integer, server_default="100")
    openai_daily_token_limit: Mapped[int] = mapped_column(Integer, server_default="10000")
    openai_monthly_token_limit: Mapped[int] = mapped_column(Integer, server_default="50000")

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
