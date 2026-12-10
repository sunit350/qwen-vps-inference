"""Add token reservation fields.

Revision ID: 3e702bb97968
Revises: a7277d423297
Create Date: 2026-12-10 11:52:18.260049
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "3e702bb97968"
down_revision: Union[str, Sequence[str], None] = "a7277d423297"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:

    op.add_column(
        "usage_events",
        sa.Column(
            "reserved_input_tokens",
            sa.Integer(),
            server_default="0",
            nullable=False,
        ),
    )

    op.add_column(
        "usage_events",
        sa.Column(
            "reserved_output_tokens",
            sa.Integer(),
            server_default="0",
            nullable=False,
        ),
    )

    op.add_column(
        "usage_events",
        sa.Column(
            "reserved_total_tokens",
            sa.Integer(),
            server_default="0",
            nullable=False,
        ),
    )

    op.create_check_constraint(
        "ck_usage_reserved_input_tokens",
        "usage_events",
        "reserved_input_tokens >= 0",
    )

    op.create_check_constraint(
        "ck_usage_reserved_output_tokens",
        "usage_events",
        "reserved_output_tokens >= 0",
    )

    op.create_check_constraint(
        "ck_usage_reserved_total_tokens",
        "usage_events",
        "reserved_total_tokens >= 0",
    )

    op.create_check_constraint(
        "ck_usage_reservation_total",
        "usage_events",
        "reserved_total_tokens = "
        "reserved_input_tokens + reserved_output_tokens",
    )


def downgrade() -> None:

    op.drop_constraint(
        "ck_usage_reservation_total",
        "usage_events",
        type_="check",
    )

    op.drop_constraint(
        "ck_usage_reserved_total_tokens",
        "usage_events",
        type_="check",
    )

    op.drop_constraint(
        "ck_usage_reserved_output_tokens",
        "usage_events",
        type_="check",
    )

    op.drop_constraint(
        "ck_usage_reserved_input_tokens",
        "usage_events",
        type_="check",
    )

    op.drop_column(
        "usage_events",
        "reserved_total_tokens",
    )

    op.drop_column(
        "usage_events",
        "reserved_output_tokens",
    )

    op.drop_column(
        "usage_events",
        "reserved_input_tokens",
    )
