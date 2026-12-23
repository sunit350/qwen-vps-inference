import uuid

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from database.models import (
    User,
    UserRole,
    UserLimit,
    AdminAuditLog,
    RegisteredModel,
)

from gateway.admin.schemas import UserLimitsUpdate
from gateway.registry.service import LOCAL_PROVIDER
from gateway.providers.openai import OPENAI_PROVIDER


def get_user_limits(
    db: Session,
    user_id: uuid.UUID,
) -> UserLimit:

    limits = db.get(UserLimit, user_id)

    if limits is None:
        raise HTTPException(
            status_code=404,
            detail="User limits not found",
        )

    return limits


def update_user_limits(
    db: Session,
    admin: User,
    user_id: uuid.UUID,
    request: UserLimitsUpdate,
) -> UserLimit:

    user = db.scalar(
        select(User)
        .where(User.id == user_id)
        .with_for_update()
    )

    if user is None:
        raise HTTPException(
            status_code=404,
            detail="User not found",
        )

    changes = request.model_dump(exclude_unset=True, exclude={"reason"})
    is_admin_target = user.role == UserRole.ADMIN
    if is_admin_target and (
        user.id != admin.id
        or changes.keys() - {"allowed_models", "openai_allowed_models"}
    ):
        raise HTTPException(
            status_code=403,
            detail="Administrator limits cannot be modified",
        )

    limits = db.scalar(
        select(UserLimit)
        .where(UserLimit.user_id == user_id)
        .with_for_update()
    )

    if limits is None:
        raise HTTPException(
            status_code=404,
            detail="User limits not found",
        )

    if not changes:
        raise HTTPException(
            status_code=400,
            detail="No limits provided",
        )

    if any(value is None for value in changes.values()):
        raise HTTPException(
            status_code=422,
            detail="Limit values cannot be null",
        )

    for field, provider in (("allowed_models", LOCAL_PROVIDER), ("openai_allowed_models", OPENAI_PROVIDER)):
        if field not in changes:
            continue
        requested_models = set(changes[field])
        known_models = db.scalars(
            select(RegisteredModel.model_id).where(
                RegisteredModel.provider == provider,
                RegisteredModel.model_id.in_(requested_models),
            )
        )
        invalid_models = requested_models.difference(known_models)

        if invalid_models:
            raise HTTPException(
                status_code=400,
                detail={
                    "message": "Unsupported models",
                    "models": sorted(invalid_models),
                },
            )

        changes[field] = list(dict.fromkeys(changes[field]))

    previous_values = {}
    new_values = {}

    for field, value in changes.items():

        old_value = getattr(limits, field)

        if old_value != value:
            previous_values[field] = old_value
            new_values[field] = value
            setattr(limits, field, value)

    if not new_values:
        return limits

    audit_log = AdminAuditLog(
        admin_id=admin.id,
        target_user_id=user_id,
        action="model_access.updated" if is_admin_target else "quota.updated",
        previous_values=previous_values,
        new_values=new_values,
        reason=request.reason,
    )

    db.add(audit_log)

    try:
        db.commit()
    except Exception:
        db.rollback()
        raise

    db.refresh(limits)

    return limits
