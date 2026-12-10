
import os

import httpx
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
from gateway.schemas import InferenceRequest, InferenceResponse
# from gateway.providers.llamacpp import LlamaCppProvider
from gateway.auth.router import router as auth_router
from gateway.admin.router import router as admin_router
from gateway.api_keys.router import router as api_keys_router
from gateway.inference.service import execute_inference

from gateway.schemas import GenerationParameters
from fastapi import Depends

from gateway.auth.inference_auth import (
    AuthContext,
    get_inference_auth,
)
# local_provider = LlamaCppProvider()

app = FastAPI(title="Multi-Model AI Gateway", version="0.1.0")
# app.include_router(auth_router)
# app.include_router(admin_router)
# app.include_router(auth_router)
# app.include_router(admin_router)
# app.include_router(api_keys_router)
app.include_router(auth_router)
app.include_router(admin_router)
app.include_router(api_keys_router)

LLAMA_URL = os.getenv("LLAMA_URL", "http://127.0.0.1:8080")

MODEL_MAP = {
    "fast": "qwen3-0.6b-q4_k_m",
    "general": "qwen3-1.7b-q4_k_m",
    "coding": "qwen2.5-coder-1.5b-q4_k_m",
    "reasoning": "deepseek-r1-distill-qwen-1.5b-q4_k_m",
    "advanced": "qwen3-8b-q4_k_m",
}


class ChatRequest(BaseModel):
    task_type: str
    message: str = Field(min_length=1, max_length=10000)


@app.get("/health")
async def health():
    return {"status": "ok", "service": "ai-gateway"}


@app.get("/models")
async def models(
    auth: AuthContext = Depends(get_inference_auth),
):
    return {"available_tasks": MODEL_MAP}


@app.post("/chat")
async def chat(
    request: ChatRequest,
    auth: AuthContext = Depends(get_inference_auth),
):

    model = MODEL_MAP.get(request.task_type)

    if model is None:
        raise HTTPException(
            status_code=400,
            detail="Unsupported task_type",
        )

    inference_request = InferenceRequest(
        provider="local",
        model=model,
        prompt=request.message,
        parameters=GenerationParameters(
            temperature=0.2,
            max_tokens=256,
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
    response_model=InferenceResponse,
)
async def inference(
    request: InferenceRequest,
    auth: AuthContext = Depends(get_inference_auth),
):

    if request.model not in MODEL_MAP.values():
        raise HTTPException(
            status_code=400,
            detail="Unsupported local model",
        )

    return await execute_inference(
        request=request,
        auth=auth,
    )