from datetime import datetime, timezone

from sqlalchemy import BigInteger, case, func

from database.models import RequestStatus, UsageEvent


def valid_actual_usage():
    return (
        (UsageEvent.status == RequestStatus.SUCCESS)
        & (UsageEvent.input_tokens > 0)
        & (UsageEvent.output_tokens >= 0)
        & (
            UsageEvent.total_tokens
            == UsageEvent.input_tokens.cast(BigInteger) + UsageEvent.output_tokens
        )
    )


def charged_token_count():
    return case(
        (valid_actual_usage(), UsageEvent.total_tokens),
        else_=func.nullif(UsageEvent.reserved_total_tokens, 0),
    )


def quota_period_starts(at: datetime) -> tuple[datetime, datetime]:
    day = at.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    return day, day.replace(day=1)
