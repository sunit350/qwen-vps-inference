from datetime import datetime, timezone
from database.models import UserRole

from fastapi import (
    Depends,
    HTTPException,
    Request,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from database.connection import get_db
from database.models import (
    User,
    UserSession,
    UserStatus,
)
from gateway.security.sessions import (
    SESSION_COOKIE_NAME,
    hash_session_token,
)


def get_current_session(
    request: Request,
    db: Session = Depends(get_db),
) -> UserSession:

    token = request.cookies.get(
        SESSION_COOKIE_NAME
    )

    if not token or len(token) > 128:
        raise HTTPException(
            status_code=401,
            detail="Authentication required",
        )

    session = db.scalar(
        select(UserSession).where(
            UserSession.token_hash
            == hash_session_token(token),
            UserSession.revoked_at.is_(None),
            UserSession.expires_at
            > datetime.now(timezone.utc),
        )
    )

    if session is None:
        raise HTTPException(
            status_code=401,
            detail="Invalid or expired session",
        )

    return session


def get_current_user(
    session: UserSession = Depends(
        get_current_session
    ),
    db: Session = Depends(get_db),
) -> User:

    user = db.get(User, session.user_id)

    if user is None:
        raise HTTPException(
            status_code=401,
            detail="Invalid account",
        )

    if user.status != UserStatus.ACTIVE:
        raise HTTPException(
            status_code=403,
            detail="Account is not active",
        )

    return user
def require_admin(
    user: User = Depends(get_current_user),
) -> User:

    if user.role != UserRole.ADMIN:
        raise HTTPException(
            status_code=403,
            detail="Administrator access required",
        )

    return user