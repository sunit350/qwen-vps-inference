"""Add OpenAI model policy, quotas, and provider-scoped attempt capacity."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB


revision = "782c2ca5719b"
down_revision = "48ca932d16ae"
branch_labels = None
depends_on = None


OPENAI_LIMITS = {
    "openai_daily_request_limit": "20",
    "openai_monthly_request_limit": "100",
    "openai_daily_token_limit": "10000",
    "openai_monthly_token_limit": "50000",
}


def upgrade():
    op.add_column(
        "inference_attempts", sa.Column("provider", sa.String(50), nullable=False, server_default="local"),
    )
    op.create_index(
        "ix_attempt_active_provider", "inference_attempts", ["provider"],
        postgresql_where=sa.text("released_at IS NULL"),
    )
    op.add_column(
        "user_limits",
        sa.Column("openai_allowed_models", JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
    )
    for column, default in OPENAI_LIMITS.items():
        op.add_column("user_limits", sa.Column(column, sa.Integer(), nullable=False, server_default=default))
    op.create_check_constraint(
        "ck_openai_quotas_nonnegative", "user_limits",
        " AND ".join(f"{column} >= 0" for column in OPENAI_LIMITS),
    )
    registry = sa.table(
        "registered_models",
        sa.column("provider", sa.String()), sa.column("model_id", sa.String()),
        sa.column("available", sa.Boolean()), sa.column("enabled", sa.Boolean()),
        sa.column("context_tokens", sa.Integer()), sa.column("max_output_tokens", sa.Integer()),
    )
    op.bulk_insert(registry, [{
        "provider": "openai", "model_id": "gpt-6-luna",
        "available": True, "enabled": False, "context_tokens": 2048, "max_output_tokens": 512,
    }])


def downgrade():
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (
                SELECT 1 FROM inference_attempts WHERE provider = 'openai' AND released_at IS NULL
            ) THEN
                RAISE EXCEPTION 'Resolve outstanding OpenAI attempts before rollback';
            END IF;
        END $$;
    """)
    op.execute("DELETE FROM inference_attempts WHERE provider = 'openai'")
    op.execute("DELETE FROM registered_models WHERE provider = 'openai' AND model_id = 'gpt-6-luna'")
    op.drop_constraint("ck_openai_quotas_nonnegative", "user_limits", type_="check")
    for column in OPENAI_LIMITS:
        op.drop_column("user_limits", column)
    op.drop_column("user_limits", "openai_allowed_models")
    op.drop_index("ix_attempt_active_provider", table_name="inference_attempts")
    op.drop_column("inference_attempts", "provider")
