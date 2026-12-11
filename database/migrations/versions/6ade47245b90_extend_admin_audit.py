"""Support dashboard browsing and provider registry audit events."""

import sqlalchemy as sa
from alembic import op


revision = "6ade47245b90"
down_revision = "91af3ec6b250"
branch_labels = None
depends_on = None


def upgrade():
    op.alter_column("admin_audit_logs", "target_user_id", nullable=True)
    op.add_column("admin_audit_logs", sa.Column("resource_provider", sa.String(50)))
    op.add_column("admin_audit_logs", sa.Column("resource_model_id", sa.String(200)))
    op.create_index("ix_audit_created_id", "admin_audit_logs", ["created_at", "id"])


def downgrade():
    op.drop_index("ix_audit_created_id", table_name="admin_audit_logs")
    op.execute("UPDATE admin_audit_logs SET target_user_id = admin_id WHERE target_user_id IS NULL")
    op.alter_column("admin_audit_logs", "target_user_id", nullable=False)
    op.drop_column("admin_audit_logs", "resource_model_id")
    op.drop_column("admin_audit_logs", "resource_provider")
