import httpx
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, inspect, select
from sqlalchemy.orm import Session

from database.connection import get_db
from database.models import AdminAuditLog, User
from gateway.auth.dependencies import require_admin
from gateway.inference.service import local_provider
from gateway.registry.schemas import RegistryEntry, RegistryUpdate
from gateway.registry.service import (
    LOCAL_PROVIDER,
    apply_local_snapshot,
    configure_model,
    list_registry,
)


router = APIRouter(
    prefix="/admin/models", tags=["Administration"], dependencies=[Depends(require_admin)],
)


@router.get("", response_model=list[RegistryEntry])
def admin_list_models(db: Session = Depends(get_db)):
    return list_registry(db)


@router.post("/sync", response_model=list[RegistryEntry])
def admin_sync_models(
    db: Session = Depends(get_db), admin: User = Depends(require_admin),
):
    admin_id = admin.id
    started_at = db.scalar(select(func.clock_timestamp()))
    db.rollback()
    try:
        model_ids = local_provider.list_model_ids()
    except httpx.TimeoutException:
        raise HTTPException(504, "Model discovery timed out") from None
    except (httpx.HTTPError, ValueError):
        raise HTTPException(502, "Invalid or unavailable model discovery response") from None

    with db.begin():
        apply_local_snapshot(db, model_ids, started_at)
        db.add(AdminAuditLog(
            admin_id=admin_id, action="registry.synchronized", resource_provider=LOCAL_PROVIDER,
            new_values={"discovered_models": len(model_ids)},
        ))
    return list_registry(db, LOCAL_PROVIDER)


@router.patch("/{provider}/{model_id:path}", response_model=RegistryEntry)
def admin_configure_model(
    provider: str, model_id: str, request: RegistryUpdate, db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
):
    model = configure_model(db, provider, model_id, request)
    result = RegistryEntry.model_validate(model)
    attributes = inspect(model).attrs
    previous, changed = {}, {}
    for field in ("enabled", "context_tokens", "max_output_tokens"):
        history = attributes[field].history
        if history.has_changes():
            previous[field] = history.deleted[0]
            changed[field] = history.added[0]
    if changed:
        db.add(AdminAuditLog(
            admin_id=admin.id, action="registry.model_updated",
            resource_provider=provider, resource_model_id=model_id,
            previous_values=previous, new_values=changed,
        ))
    db.commit()
    return result
