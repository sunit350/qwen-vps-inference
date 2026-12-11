from fastapi import HTTPException
from sqlalchemy.orm import Session

from database.models import (
    User,
    UserStatus,
    UserLimit,
)
from datetime import datetime

from sqlalchemy import select, func

from database.models.usage_event import UsageEvent
from gateway.auth.inference_auth import AuthContext
from gateway.providers.openai import OPENAI_PROVIDER
from gateway.schemas import InferenceInput
from gateway.usage.accounting import charged_token_count, quota_period_starts


def validate_inference_permissions(
    db: Session,
    auth: AuthContext,
    request: InferenceInput,
) -> None:

    user = db.get(User, auth.user_id)

    if user is None:
        raise HTTPException(
            status_code=401,
            detail="Invalid user",
        )

    if user.status != UserStatus.ACTIVE:
        raise HTTPException(
            status_code=403,
            detail="Account is not active",
        )

    limits = db.get(UserLimit, auth.user_id)

    if limits is None:
        raise HTTPException(
            status_code=403,
            detail="User limits are not configured",
        )

    allowed_models = limits.allowed_models
    if request.provider == OPENAI_PROVIDER:
        if auth.auth_method != "session":
            raise HTTPException(403, "OpenAI inference requires a gateway session")
        if not limits.allow_external_providers:
            raise HTTPException(
                status_code=403,
                detail="External providers are restricted",
            )
        allowed_models = limits.openai_allowed_models

    if request.model not in allowed_models:
        raise HTTPException(
            status_code=403,
            detail="Access to this model is restricted",
        )

    if request.parameters.max_tokens > limits.max_output_tokens:
        raise HTTPException(
            status_code=403,
            detail=(
                "Maximum permitted output tokens: "
                f"{limits.max_output_tokens}"
            ),
        )

def lock_user_quota(
    db: Session,
    user_id,
) -> UserLimit:

    # Match the locking order used by admin operations.
    user = db.scalar(
        select(User)
        .where(User.id == user_id)
        # Allow foreign-key checks by key revocation while serializing user updates.
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )

    if user is None:
        raise HTTPException(
            status_code=401,
            detail="Invalid user",
        )

    if user.status != UserStatus.ACTIVE:
        raise HTTPException(
            status_code=403,
            detail="Account is not active",
        )

    limits = db.scalar(
        select(UserLimit)
        .where(UserLimit.user_id == user_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )

    if limits is None:
        raise HTTPException(
            status_code=403,
            detail="User limits are not configured",
        )

    return limits


def validate_request_quotas(
    db: Session,
    user_id,
    limits: UserLimit,
    admitted_at: datetime,
    provider: str | None = None,
) -> None:

    day_start, month_start = quota_period_starts(admitted_at)
    scoped = select(func.count()).select_from(UsageEvent).where(UsageEvent.user_id == user_id)
    daily_limit = limits.daily_request_limit
    monthly_limit = limits.monthly_request_limit
    prefix = ""
    if provider == OPENAI_PROVIDER:
        scoped = scoped.where(UsageEvent.provider == provider)
        daily_limit = limits.openai_daily_request_limit
        monthly_limit = limits.openai_monthly_request_limit
        prefix = "OpenAI "

    daily_requests = db.scalar(scoped.where(UsageEvent.started_at >= day_start)) or 0

    if daily_requests >= daily_limit:
        raise HTTPException(
            status_code=429,
            detail=f"{prefix}Daily request quota exceeded",
        )

    monthly_requests = db.scalar(scoped.where(UsageEvent.started_at >= month_start)) or 0

    if monthly_requests >= monthly_limit:
        raise HTTPException(
            status_code=429,
            detail=f"{prefix}Monthly request quota exceeded",
        )
def get_consumed_tokens(
    db: Session,
    user_id,
    period_start: datetime,
    provider: str | None = None,
) -> int | None:

    charged_tokens = charged_token_count()

    query = (
        select(
            func.coalesce(func.sum(charged_tokens), 0),
            func.count().filter(charged_tokens.is_(None)),
        )
        .where(
            UsageEvent.user_id == user_id,
            UsageEvent.started_at >= period_start,
        )
    )
    if provider is not None:
        query = query.where(UsageEvent.provider == provider)
    consumed, unknown = db.execute(query).one()

    return None if unknown else int(consumed)

def validate_token_quotas(
    db: Session,
    user_id,
    limits: UserLimit,
    reserved_total_tokens: int,
    admitted_at: datetime,
    provider: str | None = None,
) -> None:

    if reserved_total_tokens <= 0:
        raise ValueError(
            "Token reservation must be positive"
        )

    day_start, month_start = quota_period_starts(admitted_at)
    daily_limit = limits.daily_token_limit
    monthly_limit = limits.monthly_token_limit
    prefix = ""
    if provider == OPENAI_PROVIDER:
        daily_limit = limits.openai_daily_token_limit
        monthly_limit = limits.openai_monthly_token_limit
        prefix = "OpenAI "

    daily_tokens = get_consumed_tokens(
        db=db,
        user_id=user_id,
        period_start=day_start,
        provider=provider,
    )

    if (
        daily_tokens is None or daily_tokens + reserved_total_tokens
        > daily_limit
    ):
        raise HTTPException(
            status_code=429,
            detail=f"{prefix}Daily token quota exceeded",
        )

    monthly_tokens = get_consumed_tokens(
        db=db,
        user_id=user_id,
        period_start=month_start,
        provider=provider,
    )

    if (
        monthly_tokens is None or monthly_tokens + reserved_total_tokens
        > monthly_limit
    ):
        raise HTTPException(
            status_code=429,
            detail=f"{prefix}Monthly token quota exceeded",
        )
