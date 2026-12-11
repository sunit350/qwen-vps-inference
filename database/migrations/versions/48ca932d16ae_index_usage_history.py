"""Index chronological request history for individual users and administrators."""

from alembic import op


revision = "48ca932d16ae"
down_revision = "2981374dfb6c"
branch_labels = None
depends_on = None


def upgrade():
    op.create_index("ix_usage_started_request", "usage_events", ["started_at", "request_id"])
    op.drop_index("ix_usage_user_started", table_name="usage_events")
    op.create_index(
        "ix_usage_user_started", "usage_events", ["user_id", "started_at", "request_id"],
    )


def downgrade():
    op.drop_index("ix_usage_user_started", table_name="usage_events")
    op.create_index("ix_usage_user_started", "usage_events", ["user_id", "started_at"])
    op.drop_index("ix_usage_started_request", table_name="usage_events")
