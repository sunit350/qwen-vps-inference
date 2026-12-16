from datetime import datetime, timedelta, timezone
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import case, func, select, tuple_
from sqlalchemy.orm import Session

from database.models import InferenceAttempt, RequestStatus, UsageEvent, UserLimit
from gateway.inference.admission import RPM_WINDOW
from gateway.providers.openai import OPENAI_PROVIDER
from gateway.quotas.service import get_consumed_tokens
from gateway.schemas import TokenUsage
from gateway.usage.accounting import charged_token_count, quota_period_starts, valid_actual_usage
from gateway.usage.schemas import (
    HistoryFilters,
    KeyStatistics,
    ModelStatistics,
    ProviderQuotaSnapshot,
    QuotaCounter,
    QuotaSnapshot,
    QuotaWindow,
    RequestHistory,
    RequestRecord,
    StatisticsFilters,
    UsageFilters,
    UsageStatistics,
    UsageSummary,
)


def _conditions(filters: UsageFilters, user_id: UUID | None):
    conditions = []
    for column, value in (
        (UsageEvent.user_id, user_id),
        (UsageEvent.provider, filters.provider),
        (UsageEvent.model, filters.model),
        (UsageEvent.api_key_id, filters.api_key_id),
        (UsageEvent.status, filters.status),
    ):
        if value is not None:
            conditions.append(column == value)
    if filters.start is not None:
        conditions.append(UsageEvent.started_at >= filters.start)
    if filters.end is not None:
        conditions.append(UsageEvent.started_at < filters.end)
    return conditions


def _parse_cursor(cursor: str) -> tuple[datetime, UUID]:
    try:
        timestamp, request_id = cursor.split("~")
        started_at = datetime.fromisoformat(timestamp)
        if started_at.tzinfo is None:
            raise ValueError("missing timezone")
        return started_at.astimezone(timezone.utc), UUID(request_id)
    except (ValueError, OverflowError):
        raise HTTPException(422, "Invalid request history cursor") from None


def _recorded_metric(column):
    return case(((column >= 0) & (column < float("inf")), column))


_INTEGER_PARAMETERS = ("top_k", "max_tokens", "seed")
_NUMBER_PARAMETERS = ("temperature", "top_p", "repeat_penalty")
_PARAMETER_NAMES = (*_INTEGER_PARAMETERS, *_NUMBER_PARAMETERS, "reasoning_effort")


def _recorded_parameters(row) -> dict[str, int | float | str]:
    parameters = {}
    for name in _INTEGER_PARAMETERS:
        value = row[name]
        if type(value) is int and value >= 0:
            parameters[name] = value
    for name in _NUMBER_PARAMETERS:
        value = row[name]
        if type(value) in (float, int) and 0 <= value < float("inf"):
            parameters[name] = value
    effort = row["reasoning_effort"]
    if isinstance(effort, str) and effort in ("none", "low", "medium"):
        parameters["reasoning_effort"] = effort
    return parameters


def history(db: Session, filters: HistoryFilters, user_id: UUID | None) -> RequestHistory:
    usage = UsageEvent
    conditions = _conditions(filters, user_id)
    if filters.cursor is not None:
        started_at, request_id = _parse_cursor(filters.cursor)
        conditions.append(tuple_(usage.started_at, usage.request_id) < tuple_(started_at, request_id))

    rows = db.execute(
        select(
            usage.request_id, usage.user_id, usage.api_key_id, usage.provider, usage.model,
            usage.status, usage.http_status, usage.error_code, usage.started_at, usage.completed_at,
            usage.estimated_cost_usd,
            usage.latency_scope,
            usage.cached_input_tokens,
            *(usage.parameters[name].label(name) for name in _PARAMETER_NAMES),
            case((valid_actual_usage(), usage.input_tokens)).label("actual_input"),
            case((valid_actual_usage(), usage.output_tokens)).label("actual_output"),
            case((valid_actual_usage(), usage.total_tokens)).label("actual_total"),
            usage.reserved_input_tokens, usage.reserved_output_tokens, usage.reserved_total_tokens,
            charged_token_count().label("charged_tokens"),
            _recorded_metric(usage.total_latency_ms).label("total_latency_ms"),
            _recorded_metric(usage.tokens_per_second).label("tokens_per_second"),
            _recorded_metric(usage.time_to_first_token_ms).label("time_to_first_token_ms"),
            _recorded_metric(usage.model_load_time_ms).label("model_load_time_ms"),
            _recorded_metric(usage.prompt_eval_ms).label("prompt_eval_ms"),
            _recorded_metric(usage.decode_ms).label("decode_ms"),
        )
        .where(*conditions)
        .order_by(usage.started_at.desc(), usage.request_id.desc())
        .limit(filters.limit + 1)
    ).mappings().all()
    items = [_request_record(row) for row in rows[:filters.limit]]
    next_cursor = None
    if len(rows) > filters.limit:
        last = items[-1]
        timestamp = last.started_at.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        next_cursor = f"{timestamp}~{last.request_id}"
    return RequestHistory(items=items, next_cursor=next_cursor)


def _request_record(row) -> RequestRecord:
    actual = None
    if row.actual_total is not None:
        actual = TokenUsage(
            input_tokens=row.actual_input, output_tokens=row.actual_output, total_tokens=row.actual_total,
        )
    reservation = None
    if row.reserved_total_tokens > 0:
        reservation = TokenUsage(
            input_tokens=row.reserved_input_tokens,
            output_tokens=row.reserved_output_tokens,
            total_tokens=row.reserved_total_tokens,
        )
    return RequestRecord.model_validate({
        **row, "actual_usage": actual, "reservation": reservation,
        "parameters": _recorded_parameters(row),
    })


def _summary_columns():
    usage = UsageEvent
    valid_actual = valid_actual_usage()
    charged = charged_token_count()
    latency = _recorded_metric(usage.total_latency_ms)
    throughput = _recorded_metric(usage.tokens_per_second)
    return (
        func.count().label("requests"),
        func.count().filter(usage.status == RequestStatus.RUNNING).label("running"),
        func.count().filter(usage.status == RequestStatus.SUCCESS).label("succeeded"),
        func.count().filter(usage.status == RequestStatus.FAILED).label("failed"),
        func.count().filter(valid_actual).label("actual_usage_requests"),
        func.sum(usage.input_tokens).filter(valid_actual).label("actual_input_tokens"),
        func.sum(usage.output_tokens).filter(valid_actual).label("actual_output_tokens"),
        func.sum(usage.total_tokens).filter(valid_actual).label("actual_total_tokens"),
        func.sum(func.nullif(usage.reserved_total_tokens, 0)).label("reserved_total_tokens"),
        func.count().filter(charged.is_(None)).label("unknown_charge_requests"),
        func.coalesce(func.sum(charged), 0).label("known_charged_tokens"),
        func.avg(latency).label("average_latency_ms"),
        func.count(latency).label("latency_samples"),
        func.avg(throughput).label("average_tokens_per_second"),
        func.count(throughput).label("throughput_samples"),
        func.sum(usage.estimated_cost_usd).label("estimated_cost_usd"),
        func.count(usage.estimated_cost_usd).label("cost_samples"),
    )


def _summary(row) -> UsageSummary:
    charged = None if row.unknown_charge_requests else row.known_charged_tokens
    return UsageSummary.model_validate({**row, "charged_tokens": charged})


def statistics(db: Session, filters: StatisticsFilters, user_id: UUID | None, *,
               include_distinct_users: bool = False) -> UsageStatistics:
    as_of = db.scalar(select(func.now()))
    conditions = _conditions(filters, user_id)
    base = select(*_summary_columns()).where(*conditions)
    model_group = (UsageEvent.provider, UsageEvent.model)
    key = UsageEvent.api_key_id
    model_query = base.add_columns(*model_group)
    if include_distinct_users:
        model_query = model_query.add_columns(func.count(func.distinct(UsageEvent.user_id)).label("distinct_users"))
    models = db.execute(
        model_query.group_by(*model_group).order_by(*model_group)
        .offset(filters.model_offset).limit(filters.group_limit + 1)
    ).mappings().all()
    keys = db.execute(
        base.add_columns(key).group_by(key).order_by(key.asc().nulls_first())
        .offset(filters.key_offset).limit(filters.group_limit + 1)
    ).mappings().all()
    return UsageStatistics(
        as_of=as_of,
        summary=_summary(db.execute(base).mappings().one()),
        by_model=[
            ModelStatistics(provider=row.provider, model=row.model, summary=_summary(row),
                            distinct_users=row.get("distinct_users"))
            for row in models[:filters.group_limit]
        ],
        by_api_key=[
            KeyStatistics(api_key_id=row.api_key_id, summary=_summary(row))
            for row in keys[:filters.group_limit]
        ],
        more_models=len(models) > filters.group_limit,
        more_api_keys=len(keys) > filters.group_limit,
        quotas=_quota_snapshot(db, user_id, as_of) if user_id is not None else None,
    )


def _counter(limit: int, used: int | None) -> QuotaCounter:
    return QuotaCounter(limit=limit, used=used, remaining=None if used is None else max(limit - used, 0))


def _quota_snapshot(db: Session, user_id: UUID, as_of: datetime) -> QuotaSnapshot | None:
    limits = db.get(UserLimit, user_id)
    if limits is None:
        return None

    def window(start, resets_at, request_limit, token_limit, provider=None):
        query = select(func.count()).select_from(UsageEvent).where(
            UsageEvent.user_id == user_id, UsageEvent.started_at >= start,
        )
        if provider is not None:
            query = query.where(UsageEvent.provider == provider)
        requests = db.scalar(query)
        tokens = get_consumed_tokens(db, user_id, start, provider)
        return QuotaWindow(
            start=start, resets_at=resets_at,
            requests=_counter(request_limit, requests), tokens=_counter(token_limit, tokens),
        )

    day, month = quota_period_starts(as_of)
    next_month = (month + timedelta(days=32)).replace(day=1)
    rolling, active = db.execute(
        select(
            func.count().filter(InferenceAttempt.started_at > as_of - RPM_WINDOW),
            func.count().filter(InferenceAttempt.released_at.is_(None)),
        ).where(InferenceAttempt.user_id == user_id)
    ).one()
    return QuotaSnapshot(
        daily=window(day, day + timedelta(days=1), limits.daily_request_limit, limits.daily_token_limit),
        monthly=window(month, next_month, limits.monthly_request_limit, limits.monthly_token_limit),
        rolling_requests=_counter(limits.requests_per_minute, rolling),
        concurrent_requests=_counter(limits.max_concurrent_requests, active),
        max_output_tokens=limits.max_output_tokens,
        openai=ProviderQuotaSnapshot(
            daily=window(
                day, day + timedelta(days=1), limits.openai_daily_request_limit,
                limits.openai_daily_token_limit, OPENAI_PROVIDER,
            ),
            monthly=window(
                month, next_month, limits.openai_monthly_request_limit,
                limits.openai_monthly_token_limit, OPENAI_PROVIDER,
            ),
        ),
    )
