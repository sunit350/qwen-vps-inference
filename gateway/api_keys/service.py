from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from sqlalchemy import select, func, or_
from sqlalchemy.orm import Session
import uuid

from database.models import AdminAuditLog, UserRole

from database.models import APIKey, User, UserStatus

from gateway.security.api_keys import generate_api_key
from gateway.api_keys.schemas import APIKeyCreate



MAX_ACTIVE_KEYS = 5


def create_api_key(
    db: Session,
    user: User,
    request: APIKeyCreate,
):

    locked_user = db.scalar(
        select(User)
        .where(User.id == user.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )

    if (
        locked_user is None
        or locked_user.status != UserStatus.ACTIVE
    ):
        raise HTTPException(
            status_code=403,
            detail="Account is not active",
        )

    now = datetime.now(timezone.utc)

    active_count = db.scalar(
        select(func.count())
        .select_from(APIKey)
        .where(
            APIKey.user_id == user.id,
            APIKey.is_active.is_(True),
            APIKey.revoked_at.is_(None),
            or_(
                APIKey.expires_at.is_(None),
                APIKey.expires_at > now,
            ),
        )
    ) or 0

    if active_count >= MAX_ACTIVE_KEYS:
        raise HTTPException(
            status_code=409,
            detail="Maximum active API keys reached",
        )

    raw_key, key_prefix, key_hash = generate_api_key()

    expires_at = None

    if request.expires_in_days is not None:
        expires_at = now + timedelta(
            days=request.expires_in_days
        )

    api_key = APIKey(
        user_id=user.id,
        name=request.name,
        key_prefix=key_prefix,
        key_hash=key_hash,
        is_active=True,
        expires_at=expires_at,
    )

    db.add(api_key)

    try:
        db.commit()
    except Exception:
        db.rollback()
        raise

    db.refresh(api_key)

    return api_key, raw_key


def list_api_keys(
    db: Session,
    user: User,
):

    keys = db.scalars(
        select(APIKey)
        .where(APIKey.user_id == user.id)
        .order_by(APIKey.created_at.desc())
    ).all()

    return keys

def revoke_api_key(
    db: Session,
    user: User,
    key_id: uuid.UUID,
    admin_override: bool = False,
) -> APIKey:

    if admin_override and user.role != UserRole.ADMIN:
        raise HTTPException(
            status_code=403,
            detail="Administrator access required",
        )

    query = select(APIKey).where(
        APIKey.id == key_id
    )

    if not admin_override:
        query = query.where(
            APIKey.user_id == user.id
        )

    api_key = db.scalar(
        query.with_for_update()
    )

    if api_key is None:
        raise HTTPException(
            status_code=404,
            detail="API key not found",
        )

    if admin_override:
        owner = db.get(User, api_key.user_id)

        if owner is None or owner.role == UserRole.ADMIN:
            raise HTTPException(
                status_code=403,
                detail="Administrator keys cannot be modified",
            )

    if not api_key.is_active or api_key.revoked_at is not None:
        return api_key

    now = datetime.now(timezone.utc)

    api_key.is_active = False
    api_key.revoked_at = now

    if admin_override:
        audit_log = AdminAuditLog(
            admin_id=user.id,
            target_user_id=api_key.user_id,
            action="api_key.revoked",
            previous_values={
                "key_id": str(api_key.id),
                "is_active": True,
            },
            new_values={
                "key_id": str(api_key.id),
                "is_active": False,
            },
            reason="Revoked by administrator",
        )

        db.add(audit_log)

    try:
        db.commit()
    except Exception:
        db.rollback()
        raise

    db.refresh(api_key)

    return api_key