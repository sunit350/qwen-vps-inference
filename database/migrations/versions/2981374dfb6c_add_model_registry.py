"""Add the provider-scoped model registry and seed existing local routes."""

import sqlalchemy as sa
from alembic import op


revision = "2981374dfb6c"
down_revision = "91dc2b8a064e"
branch_labels = None
depends_on = None


def upgrade():
    models = op.create_table(
        "registered_models",
        sa.Column("provider", sa.String(50), primary_key=True),
        sa.Column("model_id", sa.String(200), primary_key=True),
        sa.Column("task_alias", sa.String(50)),
        sa.Column("available", sa.Boolean(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("context_tokens", sa.Integer()),
        sa.Column("max_output_tokens", sa.Integer()),
        sa.Column("last_synced_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("provider", "task_alias", name="uq_model_provider_task_alias"),
        sa.CheckConstraint(
            "(context_tokens IS NULL AND max_output_tokens IS NULL AND NOT enabled) OR "
            "(context_tokens IS NOT NULL AND max_output_tokens IS NOT NULL "
            "AND context_tokens BETWEEN 2 AND 2048 "
            "AND max_output_tokens BETWEEN 1 AND context_tokens - 1)",
            name="ck_model_token_limits",
        ),
    )
    op.bulk_insert(models, [
        {
            "provider": "local",
            "model_id": model_id,
            "task_alias": alias,
            "available": True,
            "enabled": True,
            "context_tokens": 2048,
            "max_output_tokens": 2047,
        }
        for alias, model_id in [
            ("fast", "qwen3-0.6b-q4_k_m"),
            ("general", "qwen3-1.7b-q4_k_m"),
            ("coding", "qwen2.5-coder-1.5b-q4_k_m"),
            ("reasoning", "deepseek-r1-distill-qwen-1.5b-q4_k_m"),
            ("advanced", "qwen3-8b-q4_k_m"),
        ]
    ])


def downgrade():
    op.drop_table("registered_models")
