import asyncio
import logging
import time

import anyio
import httpx
from datetime import datetime, timezone
from uuid import uuid4
from fastapi import HTTPException
from pydantic import SecretStr
from starlette.concurrency import run_in_threadpool

from database.connection import SessionLocal

from gateway.auth.inference_auth import AuthContext, validate_inference_credential
from gateway.inference.admission import admit_attempt, release_attempt

from gateway.schemas import (
    InferenceInput,
    InferenceResponse,
    OpenAIInferenceRequest,
)
from gateway.quotas.service import (
    lock_user_quota,
    validate_inference_permissions,
    validate_request_quotas,
    validate_token_quotas,
)
from gateway.providers.llamacpp import LlamaCppProvider
from gateway.providers.openai import OPENAI_MODEL, OpenAIError, OpenAIProvider, reserve_openai_input
from gateway.registry.service import (
    lock_inference_model,
    validate_model_context,
    validate_model_output,
)

from gateway.usage.service import (
    start_usage_event,
    complete_usage_event,
    fail_usage_event,
)


logger = logging.getLogger(__name__)

local_provider = LlamaCppProvider()
openai_provider = OpenAIProvider()

def record_start(
    request_id,
    auth: AuthContext,
    request: InferenceInput,
    input_tokens: int,
):

    output_tokens = request.parameters.max_tokens

    reserved_total_tokens = (
        input_tokens + output_tokens
    )

    with SessionLocal() as db:

        try:
            model = lock_inference_model(db, request.provider, request.model)
            limits = lock_user_quota(
                db=db,
                user_id=auth.user_id,
            )

            validate_inference_permissions(
                db=db,
                auth=auth,
                request=request,
            )
            validate_inference_credential(db, auth)
            validate_model_output(model, output_tokens)
            validate_model_context(model.context_tokens, input_tokens, output_tokens)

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
            if isinstance(request, OpenAIInferenceRequest):
                validate_request_quotas(db, auth.user_id, limits, admitted_at, provider=request.provider)
                validate_token_quotas(
                    db, auth.user_id, limits, reserved_total_tokens, admitted_at,
                    provider=request.provider,
                )

            return start_usage_event(
                db=db,
                user_id=auth.user_id,
                api_key_id=auth.api_key_id,
                request=request,
                admitted_at=admitted_at,
                reserved_input_tokens=input_tokens,
                reserved_output_tokens=output_tokens,
                request_id=request_id,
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
    request: InferenceInput,
    auth: AuthContext,
    openai_key: SecretStr | None = None,
) -> InferenceResponse:
    if isinstance(request, OpenAIInferenceRequest):
        if auth.auth_method != "session":
            raise HTTPException(403, "OpenAI inference requires a gateway session")
        if openai_key is None:
            raise HTTPException(400, "Provide one valid X-OpenAI-API-Key header")
        if request.model != OPENAI_MODEL:
            raise HTTPException(400, "Unsupported openai model")
        if openai_key.get_secret_value() in request.prompt:
            raise HTTPException(400, "Remove the OpenAI credential from the prompt")

    request_id = uuid4()
    context_tokens = await run_in_threadpool(admit_attempt, request_id, auth, request)
    backend_idle = True

    try:
        if isinstance(request, OpenAIInferenceRequest):
            try:
                input_tokens = reserve_openai_input(request.prompt)
            except UnicodeError:
                raise HTTPException(400, "Prompt must be valid UTF-8") from None
        else:
            backend_idle = False
            try:
                input_tokens = await local_provider.count_input_tokens(request)
                backend_idle = True
            except Exception as error:
                backend_idle = definitely_finished(error)
                raise tokenization_error(error) from error

        if type(input_tokens) is not int or input_tokens <= 0:
            raise HTTPException(502, "Invalid input token count")

        validate_model_context(context_tokens, input_tokens, request.parameters.max_tokens)

        backend_idle = False
        try:
            await run_in_threadpool(record_start, request_id, auth, request, input_tokens)
        except HTTPException:
            backend_idle = True
            raise

        try:
            response = await generate(request_id, request, openai_key)
        except HTTPException as error:
            backend_idle = definitely_finished(error.__cause__)
            raise

        try:
            await run_in_threadpool(record_success, request_id, response)
        except Exception as error:
            logger.error("Failed to persist inference metrics for %s", request_id)
            # Keep the attempt available for recovery of its unfinished usage row.
            raise HTTPException(503, "Usage tracking temporarily unavailable") from error

        backend_idle = True
        return response
    finally:
        if backend_idle:
            try:
                with anyio.CancelScope(shield=True):
                    await run_in_threadpool(release_attempt, request_id)
            except Exception:
                logger.error("Failed to release inference attempt %s", request_id)


def definitely_finished(error: BaseException | None) -> bool:
    if isinstance(error, OpenAIError):
        return error.finished
    if isinstance(error, httpx.HTTPStatusError):
        # Explicit rejections from the configured backend. Timeout responses
        # and proxy/server failures can arrive while a backend call is still running.
        return error.response.status_code in {400, 401, 403, 404, 405, 413, 415, 422, 429}

    # No request was sent, or a full but invalid body was received.
    return isinstance(
        error, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, ValueError)
    )


def tokenization_error(error: Exception) -> HTTPException:
    if isinstance(error, httpx.TimeoutException):
        return HTTPException(504, "Tokenization request timed out")
    if isinstance(error, httpx.HTTPError):
        return HTTPException(502, "Tokenization backend unavailable")
    logger.warning("Input token counting failed (%s)", type(error).__name__)
    return HTTPException(502, "Unable to calculate input tokens")


async def generate(
    request_id, request: InferenceInput, openai_key: SecretStr | None,
) -> InferenceResponse:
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

        except Exception as error:
            logger.error(
                "Failed to finalize usage event %s",
                request_id,
            )
            if status != 499:
                raise HTTPException(503, "Usage tracking temporarily unavailable") from error

    try:
        if isinstance(request, OpenAIInferenceRequest):
            if openai_key is None:
                raise OpenAIError(400, "OPENAI_KEY_MISSING", "OpenAI credential missing", finished=True)
            response = await openai_provider.generate(request, openai_key)
        else:
            response = await local_provider.generate(request)

        response = response.model_copy(
            update={"request_id": str(request_id)}
        )

    except asyncio.CancelledError:

        await mark_failed(499, "REQUEST_CANCELLED")
        raise

    except OpenAIError as error:
        await mark_failed(error.status, error.code)
        raise HTTPException(error.status, str(error)) from error

    except httpx.TimeoutException as error:

        await mark_failed(504, "INFERENCE_TIMEOUT")

        raise HTTPException(
            status_code=504,
            detail="Inference request timed out",
        ) from error

    except httpx.HTTPError as error:

        await mark_failed(502, "BACKEND_UNAVAILABLE")

        raise HTTPException(
            status_code=502,
            detail="Inference backend unavailable",
        ) from error

    except Exception as error:

        if isinstance(request, OpenAIInferenceRequest):
            await mark_failed(502, "OPENAI_UNEXPECTED")
            raise HTTPException(502, "OpenAI request failed") from None

        await mark_failed(500, "INTERNAL_ERROR")

        raise HTTPException(
            status_code=500,
            detail="Inference execution failed",
        ) from error

    return response
