from fastapi import HTTPException
from sqlalchemy.orm import Session

from database.models import (
    User,
    UserStatus,
    UserLimit,
)
from datetime import datetime, timezone

from sqlalchemy import BigInteger, select, func, case

from database.models.usage_event import (
    UsageEvent,
    RequestStatus,
)
from gateway.auth.inference_auth import AuthContext
from gateway.schemas import InferenceRequest


def validate_inference_permissions(
    db: Session,
    auth: AuthContext,
    request: InferenceRequest,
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

    if request.provider != "local":

        if not limits.allow_external_providers:
            raise HTTPException(
                status_code=403,
                detail="External providers are restricted",
            )

    if request.model not in limits.allowed_models:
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
) -> None:

    now = admitted_at.astimezone(timezone.utc)

    day_start = now.replace(
        hour=0,
        minute=0,
        second=0,
        microsecond=0,
    )

    month_start = day_start.replace(day=1)

    daily_requests = db.scalar(
        select(func.count())
        .select_from(UsageEvent)
        .where(
            UsageEvent.user_id == user_id,
            UsageEvent.started_at >= day_start,
        )
    ) or 0

    if daily_requests >= limits.daily_request_limit:
        raise HTTPException(
            status_code=429,
            detail="Daily request quota exceeded",
        )

    monthly_requests = db.scalar(
        select(func.count())
        .select_from(UsageEvent)
        .where(
            UsageEvent.user_id == user_id,
            UsageEvent.started_at >= month_start,
        )
    ) or 0

    if monthly_requests >= limits.monthly_request_limit:
        raise HTTPException(
            status_code=429,
            detail="Monthly request quota exceeded",
        )
def get_consumed_tokens(
    db: Session,
    user_id,
    period_start: datetime,
) -> int | None:

    valid_actual = (
        (UsageEvent.status == RequestStatus.SUCCESS)
        & (UsageEvent.input_tokens > 0)
        & (UsageEvent.output_tokens >= 0)
        & (
            UsageEvent.total_tokens
            == UsageEvent.input_tokens.cast(BigInteger) + UsageEvent.output_tokens
        )
    )
    charged_tokens = case(
        (valid_actual, UsageEvent.total_tokens),
        else_=func.nullif(UsageEvent.reserved_total_tokens, 0),
    )

    consumed, unknown = db.execute(
        select(
            func.coalesce(func.sum(charged_tokens), 0),
            func.count().filter(charged_tokens.is_(None)),
        )
        .where(
            UsageEvent.user_id == user_id,
            UsageEvent.started_at >= period_start,
        )
    ).one()

    return None if unknown else int(consumed)

def validate_token_quotas(
    db: Session,
    user_id,
    limits: UserLimit,
    reserved_total_tokens: int,
    admitted_at: datetime,
) -> None:

    if reserved_total_tokens <= 0:
        raise ValueError(
            "Token reservation must be positive"
        )

    now = admitted_at.astimezone(timezone.utc)

    day_start = now.replace(
        hour=0,
        minute=0,
        second=0,
        microsecond=0,
    )

    month_start = day_start.replace(day=1)

    daily_tokens = get_consumed_tokens(
        db=db,
        user_id=user_id,
        period_start=day_start,
    )

    if (
        daily_tokens is None or daily_tokens + reserved_total_tokens
        > limits.daily_token_limit
    ):
        raise HTTPException(
            status_code=429,
            detail="Daily token quota exceeded",
        )

    monthly_tokens = get_consumed_tokens(
        db=db,
        user_id=user_id,
        period_start=month_start,
    )

    if (
        monthly_tokens is None or monthly_tokens + reserved_total_tokens
        > limits.monthly_token_limit
    ):
        raise HTTPException(
            status_code=429,
            detail="Monthly token quota exceeded",
        )
