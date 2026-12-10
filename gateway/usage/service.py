import uuid
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from database.models.usage_event import (
    UsageEvent,
    RequestStatus,
)

from gateway.schemas import (
    InferenceRequest,
    InferenceResponse,
)


def start_usage_event(
    db: Session,
    user_id: uuid.UUID,
    api_key_id: uuid.UUID | None,
    request: InferenceRequest,
    admitted_at: datetime,
) -> uuid.UUID:

    request_id = uuid.uuid4()

    event = UsageEvent(
        request_id=request_id,
        user_id=user_id,
        api_key_id=api_key_id,
        provider=request.provider,
        model=request.model,
        parameters=request.parameters.model_dump(
            mode="json"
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

    return request_id

def complete_usage_event(
    db: Session,
    request_id: uuid.UUID,
    response: InferenceResponse,
) -> None:

    event = db.get(UsageEvent, request_id)

    if event is None:
        raise RuntimeError("Usage event not found")

    event.input_tokens = response.usage.input_tokens
    event.output_tokens = response.usage.output_tokens
    event.total_tokens = response.usage.total_tokens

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

    event.status = RequestStatus.SUCCESS
    event.http_status = 200
    event.completed_at = datetime.now(timezone.utc)

    try:
        db.commit()

    except Exception:
        db.rollback()
        raise


def fail_usage_event(
    db: Session,
    request_id: uuid.UUID,
    http_status: int,
    error_code: str,
    total_latency_ms: float | None = None,
) -> None:

    event = db.get(UsageEvent, request_id)

    if event is None:
        raise RuntimeError("Usage event not found")

    event.status = RequestStatus.FAILED
    event.http_status = http_status
    event.error_code = error_code
    event.total_latency_ms = total_latency_ms
    event.completed_at = datetime.now(timezone.utc)

    try:
        db.commit()

    except Exception:
        db.rollback()
        raise