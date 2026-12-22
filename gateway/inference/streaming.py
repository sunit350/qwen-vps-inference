import json
from collections.abc import AsyncIterator

import anyio
import httpx
from fastapi import HTTPException
from starlette.requests import ClientDisconnect
from starlette.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from gateway.auth.inference_auth import AuthContext
from gateway.inference.service import (
    InferenceAttemptState,
    definitely_finished,
    local_provider,
    persist_failure,
    persist_success,
    prepare_inference,
)
from gateway.providers.llamacpp import IncompleteCompletionStream
from gateway.schemas import InferenceRequest


def _event(name: str, data: dict) -> str:
    return f"event: {name}\ndata: {json.dumps(data, ensure_ascii=True)}\n\n"


async def _stream_events(
    request: InferenceRequest, attempt: InferenceAttemptState,
) -> AsyncIterator[str]:
    request_id = str(attempt.request_id)
    yield _event("start", {"request_id": request_id})
    upstream = local_provider.stream(request)
    attempt.can_release = False
    result = None
    try:
        try:
            async for item in upstream:
                if isinstance(item, str):
                    if not item:
                        continue
                    if attempt.ttft_ms is None:
                        attempt.ttft_ms = round(attempt.elapsed_ms(), 2)
                    yield _event("delta", {"text": item})
                else:
                    result = item
        finally:
            with anyio.CancelScope(shield=True):
                await upstream.aclose()
        if result is None:
            raise IncompleteCompletionStream("No completion metadata received")
    except Exception as error:
        attempt.can_release = definitely_finished(error)
        if isinstance(error, httpx.TimeoutException):
            status, code, message = 504, "INFERENCE_TIMEOUT", "Inference request timed out"
        elif isinstance(error, IncompleteCompletionStream):
            status, code, message = 502, "STREAM_INCOMPLETE", "Inference stream ended unexpectedly"
        else:
            status, code, message = 502, "BACKEND_UNAVAILABLE", "Inference backend unavailable"
        try:
            await persist_failure(attempt, status, code)
        except HTTPException as persistence_error:
            status, message = persistence_error.status_code, persistence_error.detail
        yield _event("error", {"request_id": request_id, "status": status, "detail": message})
        return

    try:
        response = await persist_success(attempt, result)
    except HTTPException as error:
        yield _event("error", {"request_id": request_id, "status": error.status_code, "detail": error.detail})
        return
    yield _event("complete", response.model_dump(mode="json", exclude={"answer"}))


class InferenceStreamResponse(StreamingResponse):
    media_type = "text/event-stream"

    def __init__(self, request: InferenceRequest, auth: AuthContext):
        super().__init__(iter(()), headers={
            "Cache-Control": "private, no-store", "X-Accel-Buffering": "no",
        })
        self.request = request
        self.auth = auth

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # Complete admission before committing the HTTP response headers.
        async with prepare_inference(self.request, self.auth) as attempt:
            events = _stream_events(self.request, attempt)
            sender, receiver = anyio.create_memory_object_stream[str](1)

            async def relay() -> None:
                # Keep reading the admitted backend request after a browser disconnect.
                # Only a terminal backend event can safely release its capacity.
                async with sender:
                    connected = True
                    async for event in events:
                        if connected:
                            try:
                                await sender.send(event)
                            except (anyio.BrokenResourceError, anyio.ClosedResourceError):
                                connected = False

            self.body_iterator = receiver
            try:
                async with anyio.create_task_group() as tasks:
                    tasks.start_soon(relay)
                    async with receiver:
                        try:
                            await super().__call__(scope, receive, send)
                        except ClientDisconnect:
                            pass
            finally:
                with anyio.CancelScope(shield=True):
                    try:
                        await events.aclose()
                    finally:
                        if not attempt.finalization_started:
                            await persist_failure(attempt, 499, "REQUEST_CANCELLED")
