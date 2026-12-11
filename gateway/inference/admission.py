import os
from datetime import timedelta
from math import ceil
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from database.connection import SessionLocal
from database.models import InferenceAttempt
from gateway.auth.inference_auth import AuthContext, validate_inference_credential
from gateway.providers.openai import OPENAI_PROVIDER
from gateway.quotas.service import lock_user_quota, validate_inference_permissions
from gateway.registry.service import lock_inference_model, validate_model_output
from gateway.schemas import InferenceInput


LOCAL_GLOBAL_CONCURRENCY = int(os.getenv("LOCAL_GLOBAL_CONCURRENCY", "1"))
OPENAI_GLOBAL_CONCURRENCY = int(os.getenv("OPENAI_GLOBAL_CONCURRENCY", "1"))
if LOCAL_GLOBAL_CONCURRENCY < 0:
    raise ValueError("LOCAL_GLOBAL_CONCURRENCY must be non-negative")
if OPENAI_GLOBAL_CONCURRENCY < 0:
    raise ValueError("OPENAI_GLOBAL_CONCURRENCY must be non-negative")

RPM_WINDOW = timedelta(seconds=60)


def lock_admission(db: Session) -> None:
    # Shared by every gateway worker connected to this database.
    db.execute(select(func.pg_advisory_xact_lock(834619204572)))


def admit_attempt(attempt_id: UUID, auth: AuthContext, request: InferenceInput) -> int:
    with SessionLocal.begin() as db:
        lock_admission(db)
        model = lock_inference_model(db, request.provider, request.model)
        limits = lock_user_quota(db, auth.user_id)
        validate_inference_permissions(db, auth, request)
        validate_inference_credential(db, auth)
        validate_model_output(model, request.parameters.max_tokens)

        now = db.scalar(select(func.clock_timestamp()))
        cutoff = now - RPM_WINDOW
        recent = InferenceAttempt.started_at > cutoff
        owned = InferenceAttempt.user_id == auth.user_id
        active = InferenceAttempt.released_at.is_(None)

        if limits.requests_per_minute == 0:
            raise HTTPException(429, "Inference rate limit is zero")

        # If the administrator lowered the limit, several attempts may need to expire.
        blocking_start = db.scalar(
            select(InferenceAttempt.started_at)
            .where(owned, recent)
            .order_by(InferenceAttempt.started_at.desc())
            .offset(limits.requests_per_minute - 1)
            .limit(1)
        )
        if blocking_start is not None:
            retry_after = ceil((blocking_start + RPM_WINDOW - now).total_seconds())
            raise HTTPException(
                429,
                "Inference rate limit exceeded",
                headers={"Retry-After": str(retry_after)},
            )

        user_active = db.scalar(
            select(func.count()).select_from(InferenceAttempt).where(owned, active)
        )
        if user_active >= limits.max_concurrent_requests:
            raise HTTPException(429, "User inference concurrency limit reached")

        global_active = db.scalar(
            select(func.count()).select_from(InferenceAttempt).where(
                active, InferenceAttempt.provider == request.provider,
            )
        )
        global_limit, backend = (
            (OPENAI_GLOBAL_CONCURRENCY, "OpenAI")
            if request.provider == OPENAI_PROVIDER
            else (LOCAL_GLOBAL_CONCURRENCY, "Local")
        )
        if global_active >= global_limit:
            raise HTTPException(429, f"{backend} inference concurrency limit reached")

        db.execute(
            delete(InferenceAttempt).where(
                owned, ~active, InferenceAttempt.started_at <= cutoff
            )
        )
        db.add(InferenceAttempt(
            id=attempt_id, user_id=auth.user_id, provider=request.provider, started_at=now,
        ))
        return model.context_tokens


def release_attempt(attempt_id: UUID) -> None:
    with SessionLocal.begin() as db:
        db.execute(
            update(InferenceAttempt)
            .where(InferenceAttempt.id == attempt_id, InferenceAttempt.released_at.is_(None))
            .values(released_at=func.clock_timestamp())
        )
