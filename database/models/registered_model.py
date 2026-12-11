from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, DateTime, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from database.connection import Base


class RegisteredModel(Base):
    __tablename__ = "registered_models"
    __table_args__ = (
        UniqueConstraint("provider", "task_alias", name="uq_model_provider_task_alias"),
        CheckConstraint(
            "(context_tokens IS NULL AND max_output_tokens IS NULL AND NOT enabled) OR "
            "(context_tokens IS NOT NULL AND max_output_tokens IS NOT NULL "
            "AND context_tokens BETWEEN 2 AND 2048 "
            "AND max_output_tokens BETWEEN 1 AND context_tokens - 1)",
            name="ck_model_token_limits",
        ),
    )

    provider: Mapped[str] = mapped_column(String(50), primary_key=True)
    model_id: Mapped[str] = mapped_column(String(200), primary_key=True)
    task_alias: Mapped[str | None] = mapped_column(String(50))
    available: Mapped[bool] = mapped_column(Boolean)
    enabled: Mapped[bool] = mapped_column(Boolean)
    context_tokens: Mapped[int | None] = mapped_column(Integer)
    max_output_tokens: Mapped[int | None] = mapped_column(Integer)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
