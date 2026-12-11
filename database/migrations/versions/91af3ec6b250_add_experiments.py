"""Persist bounded experiment plans and trial outcomes."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB


revision = "91af3ec6b250"
down_revision = "5c8e77da24ac"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "experiments",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("config", JSONB(), nullable=False),
        sa.Column("trials", JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("deadline_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_experiments_owner_created", "experiments", ["user_id", "created_at"])
    op.create_index("ix_experiments_status_deadline", "experiments", ["status", "deadline_at"])


def downgrade():
    op.drop_table("experiments")
