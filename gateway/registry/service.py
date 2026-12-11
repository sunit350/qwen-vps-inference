from datetime import datetime

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from database.models import RegisteredModel, UserLimit
from gateway.providers.openai import OPENAI_PROVIDER
from gateway.registry.schemas import ModelCatalog, ModelInfo, RegistryUpdate


LOCAL_PROVIDER = "local"


def catalog(db: Session, user_id, *, session_auth: bool = True) -> ModelCatalog:
    models = list_registry(db)
    limits = db.get(UserLimit, user_id)
    allowed = {}
    if limits is not None:
        allowed[LOCAL_PROVIDER] = set(limits.allowed_models)
        if limits.allow_external_providers and session_auth:
            allowed[OPENAI_PROVIDER] = set(limits.openai_allowed_models)
    return ModelCatalog(
        available_tasks={
            model.task_alias: model.model_id for model in models
            if model.provider == LOCAL_PROVIDER and model.task_alias is not None
        },
        models=[
            ModelInfo.model_validate(model) for model in models
            if model.enabled and model.available and model.model_id in allowed.get(model.provider, ())
        ],
    )


def resolve_local_alias(db: Session, task_alias: str) -> RegisteredModel:
    model = db.scalar(
        select(RegisteredModel).where(
            RegisteredModel.provider == LOCAL_PROVIDER,
            RegisteredModel.task_alias == task_alias,
        )
    )
    if model is None:
        raise HTTPException(400, "Unsupported task_type")
    return model


def lock_inference_model(db: Session, provider: str, model_id: str) -> RegisteredModel:
    model = db.scalar(
        select(RegisteredModel)
        .where(RegisteredModel.provider == provider, RegisteredModel.model_id == model_id)
        .with_for_update(read=True)
    )
    if model is None:
        raise HTTPException(400, f"Unsupported {provider} model")
    if not model.enabled:
        raise HTTPException(403, "Model is disabled")
    if not model.available:
        raise HTTPException(503, "Model is unavailable")
    return model


def validate_model_output(model: RegisteredModel, output_tokens: int) -> None:
    if output_tokens > model.max_output_tokens:
        raise HTTPException(400, f"Model output limit is {model.max_output_tokens} tokens")


def validate_model_context(context_tokens: int, input_tokens: int, output_tokens: int) -> None:
    if input_tokens + output_tokens > context_tokens:
        raise HTTPException(400, "Requested tokens exceed model context limit")


def list_registry(db: Session, provider: str | None = None) -> list[RegisteredModel]:
    query = select(RegisteredModel).order_by(RegisteredModel.provider, RegisteredModel.model_id)
    if provider is not None:
        query = query.where(RegisteredModel.provider == provider)
    return list(db.scalars(query))


def apply_local_snapshot(
    db: Session, model_ids: set[str], started_at: datetime,
) -> None:
    db.execute(select(func.pg_advisory_xact_lock(834619204573)))
    models = list(db.scalars(
        select(RegisteredModel)
        .where(RegisteredModel.provider == LOCAL_PROVIDER)
        .order_by(RegisteredModel.model_id)
        .with_for_update()
    ))
    if any(model.last_synced_at and model.last_synced_at >= started_at for model in models):
        return

    for model in models:
        model.available = model.model_id in model_ids
        model.last_synced_at = started_at

    for model_id in sorted(model_ids - {model.model_id for model in models}):
        db.add(RegisteredModel(
            provider=LOCAL_PROVIDER, model_id=model_id, available=True, enabled=False,
            last_synced_at=started_at,
        ))


def configure_model(
    db: Session, provider: str, model_id: str, request: RegistryUpdate,
) -> RegisteredModel:
    model = db.scalar(
        select(RegisteredModel)
        .where(RegisteredModel.provider == provider, RegisteredModel.model_id == model_id)
        .with_for_update()
    )
    if model is None:
        raise HTTPException(404, "Model not found")

    changes = request.model_dump(exclude_unset=True)
    if not changes or any(value is None for value in changes.values()):
        raise HTTPException(422, "Provide one or more non-null model settings")

    context_tokens = changes.get("context_tokens", model.context_tokens)
    max_output_tokens = changes.get("max_output_tokens", model.max_output_tokens)
    enabled = changes.get("enabled", model.enabled)
    if context_tokens is None or max_output_tokens is None:
        if enabled or context_tokens is not None or max_output_tokens is not None:
            raise HTTPException(422, "Configure both token limits before enabling a model")
    elif max_output_tokens >= context_tokens:
        raise HTTPException(422, "Model output limit must be smaller than its context limit")

    for field, value in changes.items():
        setattr(model, field, value)
    return model
