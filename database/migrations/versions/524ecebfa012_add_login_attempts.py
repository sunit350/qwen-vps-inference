"""Persist short-lived login throttling buckets across gateway workers."""

import sqlalchemy as sa
from alembic import op


revision = "524ecebfa012"
down_revision = "6ade47245b90"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "login_attempts",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("source_digest", sa.String(64), nullable=False),
        sa.Column("account_digest", sa.String(64), nullable=False),
        sa.Column("attempted_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_login_source_at", "login_attempts", ["source_digest", "attempted_at"])
    op.create_index("ix_login_account_at", "login_attempts", ["account_digest", "attempted_at"])
    op.create_index("ix_login_attempted_at", "login_attempts", ["attempted_at"])


def downgrade():
    op.drop_table("login_attempts")
