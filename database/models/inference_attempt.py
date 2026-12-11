from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, Index, String, Uuid, text
from sqlalchemy.orm import Mapped, mapped_column

from database.connection import Base


class InferenceAttempt(Base):
    __tablename__ = "inference_attempts"
    __table_args__ = (
        Index("ix_attempt_user_started", "user_id", "started_at"),
        Index(
            "ix_attempt_active",
            "user_id",
            postgresql_where=text("released_at IS NULL"),
        ),
        Index(
            "ix_attempt_active_provider", "provider",
            postgresql_where=text("released_at IS NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    user_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="RESTRICT")
    )
    provider: Mapped[str] = mapped_column(String(50), server_default="local")
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
