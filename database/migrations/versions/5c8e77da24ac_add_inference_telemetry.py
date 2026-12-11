"""Persist provider timings, cache usage, and the latency measurement scope."""

import sqlalchemy as sa
from alembic import op


revision = "5c8e77da24ac"
down_revision = "782c2ca5719b"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("usage_events", sa.Column("latency_scope", sa.String(32)))
    op.add_column("usage_events", sa.Column("prompt_eval_ms", sa.Float()))
    op.add_column("usage_events", sa.Column("decode_ms", sa.Float()))
    op.add_column("usage_events", sa.Column("cached_input_tokens", sa.Integer()))


def downgrade():
    for column in ("cached_input_tokens", "decode_ms", "prompt_eval_ms", "latency_scope"):
        op.drop_column("usage_events", column)
