"""Track gateway attempts and outstanding local backend capacity."""

import sqlalchemy as sa
from alembic import op


revision = "91dc2b8a064e"
down_revision = "3e702bb97968"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "inference_attempts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("released_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_attempt_user_started", "inference_attempts", ["user_id", "started_at"]
    )
    op.create_index(
        "ix_attempt_active",
        "inference_attempts",
        ["user_id"],
        postgresql_where=sa.text("released_at IS NULL"),
    )
    op.execute(
        """
        INSERT INTO inference_attempts (id, user_id, started_at)
        SELECT request_id, user_id, started_at
        FROM usage_events
        WHERE provider = 'local' AND status = 'RUNNING'
        """
    )


def downgrade():
    op.drop_table("inference_attempts")
