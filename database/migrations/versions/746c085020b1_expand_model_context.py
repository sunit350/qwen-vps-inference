"""Expand the hosted model context to 4096 tokens."""

from alembic import op


revision = "746c085020b1"
down_revision = "524ecebfa012"
branch_labels = None
depends_on = None


def _replace_limit(max_context: int) -> None:
    op.drop_constraint("ck_model_token_limits", "registered_models", type_="check")
    op.create_check_constraint(
        "ck_model_token_limits",
        "registered_models",
        "(context_tokens IS NULL AND max_output_tokens IS NULL AND NOT enabled) OR "
        "(context_tokens IS NOT NULL AND max_output_tokens IS NOT NULL "
        f"AND context_tokens BETWEEN 2 AND {max_context} "
        "AND max_output_tokens BETWEEN 1 AND context_tokens - 1)",
    )


def upgrade() -> None:
    _replace_limit(4096)
    op.execute(
        "UPDATE registered_models SET context_tokens = 4096 "
        "WHERE provider = 'local' AND context_tokens = 2048"
    )


def downgrade() -> None:
    op.execute(
        "UPDATE registered_models SET context_tokens = 2048, "
        "max_output_tokens = LEAST(max_output_tokens, 2047) "
        "WHERE context_tokens > 2048"
    )
    _replace_limit(2048)
