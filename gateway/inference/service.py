import asyncio
import logging
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

import anyio
import httpx
from datetime import datetime, timezone
from uuid import UUID, uuid4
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
    is_valid_token_usage,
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


@dataclass
class InferenceAttemptState:
    request_id: UUID = field(default_factory=uuid4)
    started: float = field(default_factory=lambda: time.perf_counter())
    can_release: bool = True
    finalized: bool = False
    finalization_started: bool = False
    ttft_ms: float | None = None

    def elapsed_ms(self) -> float:
        return (time.perf_counter() - self.started) * 1000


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
    ttft_ms=None,
):

    with SessionLocal() as db:
        fail_usage_event(
            db=db,
            request_id=request_id,
            http_status=http_status,
            error_code=error_code,
            total_latency_ms=latency_ms,
            time_to_first_token_ms=ttft_ms,
        )


@asynccontextmanager
async def prepare_inference(
    request: InferenceInput,
    auth: AuthContext,
    openai_key: SecretStr | None = None,
    *,
    request_id: UUID | None = None,
    token_budget: int | None = None,
):
    if isinstance(request, OpenAIInferenceRequest):
        if auth.auth_method != "session":
            raise HTTPException(403, "OpenAI inference requires a gateway session")
        if openai_key is None:
            raise HTTPException(400, "Provide one valid X-OpenAI-API-Key header")
        if request.model != OPENAI_MODEL:
            raise HTTPException(400, "Unsupported openai model")
        if openai_key.get_secret_value() in request.prompt:
            raise HTTPException(400, "Remove the OpenAI credential from the prompt")

    attempt = InferenceAttemptState()
    if request_id is not None:
        attempt.request_id = request_id
    context_tokens = await run_in_threadpool(admit_attempt, attempt.request_id, auth, request)

    try:
        if isinstance(request, OpenAIInferenceRequest):
            try:
                input_tokens = reserve_openai_input(request.prompt)
            except UnicodeError:
                raise HTTPException(400, "Prompt must be valid UTF-8") from None
        else:
            attempt.can_release = False
            try:
                input_tokens = await local_provider.count_input_tokens(request)
                attempt.can_release = True
            except Exception as error:
                attempt.can_release = definitely_finished(error)
                raise tokenization_error(error) from error

        if type(input_tokens) is not int or input_tokens <= 0:
            raise HTTPException(502, "Invalid input token count")

        validate_model_context(context_tokens, input_tokens, request.parameters.max_tokens)
        if token_budget is not None and input_tokens + request.parameters.max_tokens > token_budget:
            raise HTTPException(422, "Experiment token budget exhausted")

        attempt.can_release = False
        try:
            await run_in_threadpool(record_start, attempt.request_id, auth, request, input_tokens)
        except HTTPException:
            attempt.can_release = True
            raise

        attempt.can_release = True
        yield attempt
    finally:
        if attempt.can_release:
            try:
                with anyio.CancelScope(shield=True):
                    await run_in_threadpool(release_attempt, attempt.request_id)
            except Exception:
                logger.error("Failed to release inference attempt %s", attempt.request_id)


async def execute_inference(
    request: InferenceInput, auth: AuthContext, openai_key: SecretStr | None = None,
    *, request_id: UUID | None = None, token_budget: int | None = None,
) -> InferenceResponse:
    async with prepare_inference(
        request, auth, openai_key, request_id=request_id, token_budget=token_budget,
    ) as attempt:
        attempt.can_release = False
        try:
            response = await generate(attempt, request, openai_key)
        except HTTPException as error:
            attempt.can_release = attempt.finalized and definitely_finished(error.__cause__)
            raise
        return await persist_success(attempt, response)


async def persist_success(attempt: InferenceAttemptState, response: InferenceResponse) -> InferenceResponse:
    elapsed = attempt.elapsed_ms()
    usage = response.usage
    throughput = None
    if elapsed > 0 and is_valid_token_usage(usage.input_tokens, usage.output_tokens, usage.total_tokens):
        throughput = round(usage.output_tokens * 1000 / elapsed, 2)
    response = response.model_copy(update={
        "request_id": str(attempt.request_id),
        "metrics": response.metrics.model_copy(update={
            "latency_scope": "gateway_request",
            "total_latency_ms": round(elapsed, 2),
            "tokens_per_second": throughput,
            "time_to_first_token_ms": attempt.ttft_ms,
        }),
    })
    attempt.finalization_started = True
    try:
        await run_in_threadpool(record_success, attempt.request_id, response)
    except Exception as error:
        logger.error("Failed to persist inference metrics for %s", attempt.request_id)
        raise HTTPException(503, "Usage tracking temporarily unavailable") from error
    attempt.finalized = True
    attempt.can_release = True
    return response


async def persist_failure(attempt: InferenceAttemptState, status: int, code: str) -> None:
    attempt.finalization_started = True
    try:
        with anyio.CancelScope(shield=True):
            await run_in_threadpool(
                record_failure, attempt.request_id, status, code,
                round(attempt.elapsed_ms(), 2), attempt.ttft_ms,
            )
        attempt.finalized = True
    except Exception as error:
        attempt.can_release = False
        logger.error("Failed to finalize usage event %s", attempt.request_id)
        if status != 499:
            raise HTTPException(503, "Usage tracking temporarily unavailable") from error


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
    attempt: InferenceAttemptState, request: InferenceInput, openai_key: SecretStr | None,
) -> InferenceResponse:
    try:
        if isinstance(request, OpenAIInferenceRequest):
            if openai_key is None:
                raise OpenAIError(400, "OPENAI_KEY_MISSING", "OpenAI credential missing", finished=True)
            response = await openai_provider.generate(request, openai_key)
        else:
            response = await local_provider.generate(request)

    except asyncio.CancelledError:

        await persist_failure(attempt, 499, "REQUEST_CANCELLED")
        raise

    except OpenAIError as error:
        await persist_failure(attempt, error.status, error.code)
        raise HTTPException(error.status, str(error)) from error

    except httpx.TimeoutException as error:

        await persist_failure(attempt, 504, "INFERENCE_TIMEOUT")

        raise HTTPException(
            status_code=504,
            detail="Inference request timed out",
        ) from error

    except httpx.HTTPError as error:

        await persist_failure(attempt, 502, "BACKEND_UNAVAILABLE")

        raise HTTPException(
            status_code=502,
            detail="Inference backend unavailable",
        ) from error

    except Exception as error:

        if isinstance(request, OpenAIInferenceRequest):
            await persist_failure(attempt, 502, "OPENAI_UNEXPECTED")
            raise HTTPException(502, "OpenAI request failed") from None

        await persist_failure(attempt, 500, "INTERNAL_ERROR")

        raise HTTPException(
            status_code=500,
            detail="Inference execution failed",
        ) from error

    return response
