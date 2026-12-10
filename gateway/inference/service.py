import asyncio
import logging
import time

import anyio
import httpx
from datetime import datetime, timezone
from fastapi import HTTPException
from starlette.concurrency import run_in_threadpool

from database.connection import SessionLocal

from gateway.auth.inference_auth import AuthContext

from gateway.schemas import (
    InferenceRequest,
    InferenceResponse,
)
from gateway.quotas.service import (
    lock_user_quota,
    validate_inference_permissions,
    validate_request_quotas,
    validate_token_quotas,
)
from gateway.providers.llamacpp import LlamaCppProvider

from gateway.usage.service import (
    start_usage_event,
    complete_usage_event,
    fail_usage_event,
)


logger = logging.getLogger(__name__)

local_provider = LlamaCppProvider()

def check_permissions(
    auth: AuthContext,
    request: InferenceRequest,
) -> None:

    with SessionLocal() as db:
        validate_inference_permissions(
            db=db,
            auth=auth,
            request=request,
        )


def record_start(
    auth: AuthContext,
    request: InferenceRequest,
    input_tokens: int,
):

    output_tokens = request.parameters.max_tokens

    reserved_total_tokens = (
        input_tokens + output_tokens
    )

    with SessionLocal() as db:

        try:
            limits = lock_user_quota(
                db=db,
                user_id=auth.user_id,
            )

            validate_inference_permissions(
                db=db,
                auth=auth,
                request=request,
            )

            admitted_at = datetime.now(timezone.utc)

            validate_request_quotas(
                db=db,
                user_id=auth.user_id,
                limits=limits,
                admitted_at=admitted_at,
            )

            validate_token_quotas(
                db=db,
                user_id=auth.user_id,
                limits=limits,
                reserved_total_tokens=reserved_total_tokens,
                admitted_at=admitted_at,
            )

            return start_usage_event(
                db=db,
                user_id=auth.user_id,
                api_key_id=auth.api_key_id,
                request=request,
                admitted_at=admitted_at,
                reserved_input_tokens=input_tokens,
                reserved_output_tokens=output_tokens,
            )

        except Exception:
            db.rollback()
            raise

def record_success(request_id, response):

    with SessionLocal() as db:
        complete_usage_event(
            db=db,
            request_id=request_id,
            response=response,
        )


def record_failure(
    request_id,
    http_status,
    error_code,
    latency_ms,
):

    with SessionLocal() as db:
        fail_usage_event(
            db=db,
            request_id=request_id,
            http_status=http_status,
            error_code=error_code,
            total_latency_ms=latency_ms,
        )


async def execute_inference(
    request: InferenceRequest,
    auth: AuthContext,
) -> InferenceResponse:

    await run_in_threadpool(
        check_permissions,
        auth,
        request,
    )

    try:
        input_tokens = await local_provider.count_input_tokens(
            request
        )

    except httpx.TimeoutException:
        raise HTTPException(
            status_code=504,
            detail="Tokenization request timed out",
        )

    except httpx.HTTPError:
        raise HTTPException(
            status_code=502,
            detail="Tokenization backend unavailable",
        )

    except Exception:
        logger.exception("Input token counting failed")

        raise HTTPException(
            status_code=502,
            detail="Unable to calculate input tokens",
        )

    if type(input_tokens) is not int or input_tokens <= 0:
        raise HTTPException(
            status_code=502,
            detail="Invalid input token count",
        )

    context_limit = 2048

    if (
        input_tokens + request.parameters.max_tokens
        > context_limit
    ):
        raise HTTPException(
            status_code=400,
            detail="Requested tokens exceed model context limit",
        )

    request_id = await run_in_threadpool(
        record_start,
        auth,
        request,
        input_tokens,
    )

    start_time = time.perf_counter()

    async def mark_failed(status, error_code):

        latency_ms = round(
            (time.perf_counter() - start_time) * 1000,
            2,
        )

        try:
            with anyio.CancelScope(shield=True):
                await run_in_threadpool(
                    record_failure,
                    request_id,
                    status,
                    error_code,
                    latency_ms,
                )

        except Exception:
            logger.error(
                "Failed to finalize usage event %s",
                request_id,
            )

    try:
        response = await local_provider.generate(request)

        response = response.model_copy(
            update={"request_id": str(request_id)}
        )

    except asyncio.CancelledError:

        await mark_failed(499, "REQUEST_CANCELLED")
        raise

    except httpx.TimeoutException:

        await mark_failed(504, "INFERENCE_TIMEOUT")

        raise HTTPException(
            status_code=504,
            detail="Inference request timed out",
        )

    except httpx.HTTPError:

        await mark_failed(502, "BACKEND_UNAVAILABLE")

        raise HTTPException(
            status_code=502,
            detail="Inference backend unavailable",
        )

    except Exception:

        await mark_failed(500, "INTERNAL_ERROR")

        raise HTTPException(
            status_code=500,
            detail="Inference execution failed",
        )

    try:
        await run_in_threadpool(
            record_success,
            request_id,
            response,
        )

    except Exception:

        logger.error(
            "Failed to persist inference metrics for %s",
            request_id,
        )

        raise HTTPException(
            status_code=503,
            detail="Usage tracking temporarily unavailable",
        )

    return response