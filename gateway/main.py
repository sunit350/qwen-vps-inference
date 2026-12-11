
from fastapi import Depends, FastAPI, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from database.connection import SessionLocal, get_db
from gateway.auth.router import router as auth_router
from gateway.admin.router import router as admin_router
from gateway.api_keys.router import router as api_keys_router
from gateway.inference.service import execute_inference
from gateway.inference.streaming import InferenceStreamResponse
from gateway.experiments.router import router as experiments_router
from gateway.dashboard.router import ROOT as DASHBOARD_ROOT, router as dashboard_router
from gateway.monitoring.metrics import GatewayMetricsMiddleware
from gateway.monitoring.router import router as monitoring_router
from gateway.security.browser import BrowserRequestProtection
from gateway.health import router as health_router
from starlette.staticfiles import StaticFiles
from gateway.providers.openai import KEY_HEADER, parse_openai_key
from gateway.registry.router import router as registry_router
from gateway.registry.schemas import ModelCatalog
from gateway.registry.service import catalog, resolve_local_alias
from gateway.schemas import (
    GenerationParameters, InferenceInput, InferenceRequest, InferenceResponse,
    OpenAIInferenceRequest, OpenAIInferenceResponse,
)
from gateway.usage.router import admin_router as admin_usage_router
from gateway.usage.router import router as usage_router

from gateway.auth.inference_auth import (
    AuthContext,
    get_inference_auth,
)

app = FastAPI(title="Multi-Model AI Gateway", version="0.1.0")
app.add_middleware(GatewayMetricsMiddleware)
app.add_middleware(BrowserRequestProtection)
app.include_router(auth_router)
app.include_router(admin_router)
app.include_router(api_keys_router)
app.include_router(registry_router)
app.include_router(usage_router)
app.include_router(admin_usage_router)
app.include_router(experiments_router)
app.include_router(dashboard_router)
app.include_router(monitoring_router)
app.include_router(health_router)
app.mount("/dashboard/assets", StaticFiles(directory=DASHBOARD_ROOT / "assets"), name="dashboard-assets")


@app.exception_handler(RequestValidationError)
async def redact_inference_validation(request: Request, error: RequestValidationError):
    route_path = getattr(request.scope.get("route"), "path", "")
    if route_path in ("/v1/inference", "/auth/login", "/auth/register", "/auth/change-password") or route_path.startswith("/experiments"):
        # Validation errors can otherwise echo arbitrary input or extra field names.
        return JSONResponse(status_code=422, content={"detail": [
            {"loc": ["body"], "msg": "Invalid request", "type": "value_error"},
        ]})
    return await request_validation_exception_handler(request, error)


class ChatRequest(BaseModel):
    task_type: str
    message: str = Field(min_length=1, max_length=10000)


@app.get("/health")
async def health():
    return {"status": "ok", "service": "ai-gateway"}


@app.get("/models", response_model=ModelCatalog)
def models(
    auth: AuthContext = Depends(get_inference_auth),
    db: Session = Depends(get_db),
):
    return catalog(db, auth.user_id, session_auth=auth.auth_method == "session")


def chat_target(task_alias: str) -> tuple[str, int]:
    with SessionLocal() as db:
        model = resolve_local_alias(db, task_alias)
        return model.model_id, min(256, model.max_output_tokens or 256)


@app.post("/chat")
async def chat(
    request: ChatRequest,
    auth: AuthContext = Depends(get_inference_auth),
):

    model, max_tokens = await run_in_threadpool(chat_target, request.task_type)

    inference_request = InferenceRequest(
        provider="local",
        model=model,
        prompt=request.message,
        parameters=GenerationParameters(
            temperature=0.2,
            max_tokens=max_tokens,
        ),
    )

    response = await execute_inference(
        request=inference_request,
        auth=auth,
    )

    return {
        "task_type": request.task_type,
        "model": model,
        "answer": response.answer,
        "usage": {
            "prompt_tokens": response.usage.input_tokens,
            "completion_tokens": response.usage.output_tokens,
            "total_tokens": response.usage.total_tokens,
        },
        "request_id": response.request_id,
        "metrics": response.metrics.model_dump(),
    }



@app.post(
    "/v1/inference",
    response_model=OpenAIInferenceResponse | InferenceResponse,
)
async def inference(
    request: InferenceInput,
    http_request: Request,
    auth: AuthContext = Depends(get_inference_auth),
):

    openai_key = None
    if isinstance(request, OpenAIInferenceRequest):
        openai_key = parse_openai_key(http_request.headers.getlist(KEY_HEADER))
    return await execute_inference(
        request=request,
        auth=auth,
        openai_key=openai_key,
    )


@app.post("/v1/inference/stream", status_code=200, response_class=InferenceStreamResponse)
async def stream_inference(
    request: InferenceRequest, auth: AuthContext = Depends(get_inference_auth),
):
    return InferenceStreamResponse(request, auth)
