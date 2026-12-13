from fastapi import APIRouter, Depends, Query, Response

from sqlalchemy import select, func
from sqlalchemy.orm import Session

from database.connection import get_db
from database.models import AdminAuditLog, User, UserStatus

from gateway.auth.dependencies import require_admin

from gateway.admin.schemas import (
    AdminUserResponse,
    AdminUserListResponse,
    AuditPage,
)
import uuid
from database.models import APIKey
from gateway.api_keys.schemas import (
    APIKeyResponse,
    APIKeyListResponse,
)
from gateway.api_keys.service import revoke_api_key
from gateway.admin.schemas import (
    AdminActionRequest,
    AdminActionResponse,
)

from gateway.admin.service import change_user_status
from gateway.admin.schemas import (
    UserLimitsResponse,
    UserLimitsUpdate,
)

from gateway.admin.limits_service import (
    get_user_limits,
    update_user_limits,
)

router = APIRouter(
    prefix="/admin",
    tags=["Administration"],
    dependencies=[Depends(require_admin)],
)


@router.get("/audit", response_model=AuditPage)
def list_audit(
    response: Response,
    limit: int = Query(25, ge=1, le=100),
    offset: int = Query(0, ge=0, le=2_147_483_647),
    target_user_id: uuid.UUID | None = None,
    db: Session = Depends(get_db),
):
    response.headers["Cache-Control"] = "private, no-store"
    query = select(AdminAuditLog)
    if target_user_id is not None:
        query = query.where(AdminAuditLog.target_user_id == target_user_id)
    rows = db.scalars(query.order_by(
        AdminAuditLog.created_at.desc(), AdminAuditLog.id.desc(),
    ).offset(offset).limit(limit + 1)).all()
    return {"items": rows[:limit], "next_offset": offset + limit if len(rows) > limit else None}


def build_admin_user_response(
    user: User,
) -> AdminUserResponse:

    return AdminUserResponse(
        user_id=user.id,
        email=user.email,
        full_name=user.full_name,
        role=user.role.value,
        status=user.status.value,
        created_at=user.created_at,
        approved_at=user.approved_at,
        last_login_at=user.last_login_at,
    )


@router.get(
    "/users",
    response_model=AdminUserListResponse,
)
def list_users(
    account_status: UserStatus | None = None,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
):
    query = select(User)
    count_query = select(func.count()).select_from(User)

    if account_status is not None:
        query = query.where(
            User.status == account_status
        )

        count_query = count_query.where(
            User.status == account_status
        )

    total = db.scalar(count_query) or 0

    users = db.scalars(
        query.order_by(
            User.created_at.desc(),
            User.id.desc(),
        )
        .offset(offset)
        .limit(limit)
    ).all()

    return AdminUserListResponse(
        total=total,
        limit=limit,
        offset=offset,
        users=[
            build_admin_user_response(user)
            for user in users
        ],
    )


@router.get(
    "/users/pending",
    response_model=AdminUserListResponse,
)
def list_pending_users(
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
):
    return list_users(
        account_status=UserStatus.PENDING,
        limit=limit,
        offset=offset,
        db=db,
    )
# Approve
@router.post(
    "/users/{user_id}/approve",
    response_model=AdminActionResponse,
)
def approve_user(
    user_id: uuid.UUID,
    request: AdminActionRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    user = change_user_status(
        db=db,
        admin=admin,
        user_id=user_id,
        expected_status=UserStatus.PENDING,
        new_status=UserStatus.ACTIVE,
        action="user.approved",
        reason=request.reason,
    )

    return AdminActionResponse(
        message="User approved successfully",
        user=build_admin_user_response(user),
    )

# Reject
@router.post(
    "/users/{user_id}/reject",
    response_model=AdminActionResponse,
)
def reject_user(
    user_id: uuid.UUID,
    request: AdminActionRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    user = change_user_status(
        db=db,
        admin=admin,
        user_id=user_id,
        expected_status=UserStatus.PENDING,
        new_status=UserStatus.REJECTED,
        action="user.rejected",
        reason=request.reason,
    )

    return AdminActionResponse(
        message="User rejected successfully",
        user=build_admin_user_response(user),
    )
# Suspend user
@router.post(
    "/users/{user_id}/suspend",
    response_model=AdminActionResponse,
)
def suspend_user(
    user_id: uuid.UUID,
    request: AdminActionRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    user = change_user_status(
        db=db,
        admin=admin,
        user_id=user_id,
        expected_status=UserStatus.ACTIVE,
        new_status=UserStatus.SUSPENDED,
        action="user.suspended",
        reason=request.reason,
    )

    return AdminActionResponse(
        message="User suspended successfully",
        user=build_admin_user_response(user),
    )

# Reactivate user
@router.post(
    "/users/{user_id}/reactivate",
    response_model=AdminActionResponse,
)
def reactivate_user(
    user_id: uuid.UUID,
    request: AdminActionRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    user = change_user_status(
        db=db,
        admin=admin,
        user_id=user_id,
        expected_status=UserStatus.SUSPENDED,
        new_status=UserStatus.ACTIVE,
        action="user.reactivated",
        reason=request.reason,
    )

    return AdminActionResponse(
        message="User reactivated successfully",
        user=build_admin_user_response(user),
    )

@router.get(
    "/users/{user_id}/limits",
    response_model=UserLimitsResponse,
)
def read_limits(
    user_id: uuid.UUID,
    db: Session = Depends(get_db),
):
    return get_user_limits(
        db=db,
        user_id=user_id,
    )


@router.patch(
    "/users/{user_id}/limits",
    response_model=UserLimitsResponse,
)
def modify_limits(
    user_id: uuid.UUID,
    request: UserLimitsUpdate,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    return update_user_limits(
        db=db,
        admin=admin,
        user_id=user_id,
        request=request,
    )

@router.get(
    "/users/{user_id}/api-keys",
    response_model=APIKeyListResponse,
)
def admin_list_api_keys(
    user_id: uuid.UUID,
    response: Response,
    db: Session = Depends(get_db),
):
    response.headers["Cache-Control"] = "private, no-store"

    keys = db.scalars(
        select(APIKey)
        .where(APIKey.user_id == user_id)
        .order_by(APIKey.created_at.desc())
    ).all()

    return APIKeyListResponse(
        total=len(keys),
        keys=[
            APIKeyResponse.model_validate(key)
            for key in keys
        ],
    )

@router.delete(
    "/api-keys/{key_id}",
    response_model=APIKeyResponse,
)
def admin_revoke_api_key(
    key_id: uuid.UUID,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):

    api_key = revoke_api_key(
        db=db,
        user=admin,
        key_id=key_id,
        admin_override=True,
    )

    return APIKeyResponse.model_validate(api_key)
