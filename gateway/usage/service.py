import uuid
from datetime import datetime, timezone

from sqlalchemy.orm import Session
import logging

from sqlalchemy import select

from database.models import User
from database.models.usage_event import (
    UsageEvent,
    RequestStatus,
)

from gateway.schemas import (
    InferenceInput,
    InferenceResponse,
    OpenAIInferenceResponse,
    is_valid_token_usage,
)
from gateway.monitoring.metrics import (
    INFERENCE_CACHED, INFERENCE_RESERVATIONS, INFERENCE_TOKENS, provider_label, record_finalized,
)

logger = logging.getLogger(__name__)

def start_usage_event(
    db: Session,
    user_id: uuid.UUID,
    api_key_id: uuid.UUID | None,
    request: InferenceInput,
    admitted_at: datetime,
    reserved_input_tokens: int,
    reserved_output_tokens: int,
    request_id: uuid.UUID,
) -> uuid.UUID:

    event = UsageEvent(
        request_id=request_id,
        user_id=user_id,
        api_key_id=api_key_id,
        provider=request.provider,
        model=request.model,
        parameters=request.parameters.model_dump(
            mode="json"
        ),
        reserved_input_tokens=reserved_input_tokens,
        reserved_output_tokens=reserved_output_tokens,
        reserved_total_tokens=(
            reserved_input_tokens +
            reserved_output_tokens
        ),
        status=RequestStatus.RUNNING,
        started_at=admitted_at,
    )

    try:
        db.add(event)
        db.commit()

    except Exception:
        db.rollback()
        raise

    INFERENCE_RESERVATIONS.labels(provider_label(request.provider)).inc(
        reserved_input_tokens + reserved_output_tokens
    )
    return request_id

def lock_usage_event(
    db: Session,
    request_id: uuid.UUID,
) -> UsageEvent:

    user_id = db.scalar(
        select(UsageEvent.user_id)
        .where(
            UsageEvent.request_id == request_id
        )
    )

    if user_id is None:
        raise RuntimeError("Usage event not found")

    user = db.scalar(
        select(User)
        .where(User.id == user_id)
        .with_for_update()
    )

    if user is None:
        raise RuntimeError("Usage event owner not found")

    event = db.scalar(
        select(UsageEvent)
        .where(
            UsageEvent.request_id == request_id
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )

    if event is None:
        raise RuntimeError("Usage event not found")

    return event

def complete_usage_event(
    db: Session,
    request_id: uuid.UUID,
    response: InferenceResponse,
) -> None:

    try:
        event = lock_usage_event(
            db=db,
            request_id=request_id,
        )

        if event.status != RequestStatus.RUNNING:
            db.rollback()
            return

        usage = response.usage
        provider = event.provider
        valid_usage = is_valid_token_usage(usage.input_tokens, usage.output_tokens, usage.total_tokens)

        if valid_usage:

            event.input_tokens = usage.input_tokens
            event.output_tokens = usage.output_tokens
            event.total_tokens = usage.total_tokens
            if isinstance(response, OpenAIInferenceResponse):
                event.estimated_cost_usd = response.estimated_cost_usd

            if (
                usage.input_tokens
                > event.reserved_input_tokens
                or usage.output_tokens
                > event.reserved_output_tokens
                or usage.total_tokens
                > event.reserved_total_tokens
            ):
                logger.error(
                    "Token reservation exceeded: "
                    "request_id=%s reserved=%s actual=%s",
                    request_id,
                    event.reserved_total_tokens,
                    usage.total_tokens,
                )

        else:

            event.input_tokens = None
            event.output_tokens = None
            event.total_tokens = None

            logger.warning(
                "Invalid or missing token usage: "
                "request_id=%s",
                request_id,
            )

        event.total_latency_ms = (
            response.metrics.total_latency_ms
        )

        event.tokens_per_second = (
            response.metrics.tokens_per_second
        )

        event.time_to_first_token_ms = (
            response.metrics.time_to_first_token_ms
        )

        event.model_load_time_ms = (
            response.metrics.model_load_time_ms
        )
        event.latency_scope = response.metrics.latency_scope
        event.prompt_eval_ms = response.metrics.prompt_eval_ms
        event.decode_ms = response.metrics.decode_ms
        event.cached_input_tokens = response.metrics.cached_input_tokens

        event.status = RequestStatus.SUCCESS
        event.http_status = 200
        event.completed_at = datetime.now(timezone.utc)

        db.commit()

    except Exception:
        db.rollback()
        raise

    record_finalized(provider, "success", response.metrics.total_latency_ms, response.metrics.time_to_first_token_ms)
    if valid_usage:
        label = provider_label(provider)
        INFERENCE_TOKENS.labels(label, "input").inc(usage.input_tokens)
        INFERENCE_TOKENS.labels(label, "output").inc(usage.output_tokens)
        cached = response.metrics.cached_input_tokens
        if cached is not None and 0 <= cached <= usage.input_tokens:
            INFERENCE_CACHED.labels(label).inc(cached)


def fail_usage_event(
    db: Session,
    request_id: uuid.UUID,
    http_status: int,
    error_code: str,
    total_latency_ms: float | None = None,
    time_to_first_token_ms: float | None = None,
) -> None:

    try:

        event = lock_usage_event(
            db=db,
            request_id=request_id,
        )

        if event.status != RequestStatus.RUNNING:
            db.rollback()
            return

        event.status = RequestStatus.FAILED
        provider = event.provider
        event.http_status = http_status
        event.error_code = error_code
        event.total_latency_ms = total_latency_ms
        event.latency_scope = "gateway_request" if total_latency_ms is not None else None
        event.time_to_first_token_ms = time_to_first_token_ms
        event.completed_at = datetime.now(timezone.utc)

        db.commit()

    except Exception:
        db.rollback()
        raise

    record_finalized(provider, "failure", total_latency_ms, time_to_first_token_ms)
