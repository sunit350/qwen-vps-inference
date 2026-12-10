import uuid
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from database.models import (
    User,
    UserRole,
    UserStatus,
    UserSession,
    AdminAuditLog,
)


def change_user_status(
    db: Session,
    admin: User,
    user_id: uuid.UUID,
    expected_status: UserStatus,
    new_status: UserStatus,
    action: str,
    reason: str | None = None,
) -> User:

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

    if user.role == UserRole.ADMIN:
        raise HTTPException(
            status_code=403,
            detail="Administrator accounts cannot be modified",
        )

    if user.status != expected_status:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Cannot perform action on account "
                f"with status {user.status.value}"
            ),
        )

    previous_status = user.status.value
    now = datetime.now(timezone.utc)

    user.status = new_status

    if action == "user.approved":
        user.approved_at = now

    if new_status != UserStatus.ACTIVE:
        db.execute(
            update(UserSession)
            .where(
                UserSession.user_id == user.id,
                UserSession.revoked_at.is_(None),
            )
            .values(revoked_at=now)
        )

    audit_log = AdminAuditLog(
        admin_id=admin.id,
        target_user_id=user.id,
        action=action,
        previous_values={
            "status": previous_status,
        },
        new_values={
            "status": new_status.value,
        },
        reason=reason,
    )

    db.add(audit_log)

    try:
        db.commit()
    except Exception:
        db.rollback()
        raise

    db.refresh(user)

    return user