from dataclasses import dataclass
from datetime import datetime, timezone

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import select
from sqlalchemy.orm import Session
from uuid import UUID
from database.connection import get_db
from database.models import APIKey, User, UserSession, UserStatus
from gateway.auth.dependencies import get_current_session
from gateway.auth.dependencies import get_current_user

from gateway.api_keys.dependencies import (
    bearer_scheme,
    get_current_api_key,
)


@dataclass(frozen=True)
class AuthContext:
    user_id: UUID
    api_key_id: UUID | None = None
    auth_method: str = "session"
    session_id: UUID | None = None


def validate_inference_credential(db: Session, auth: AuthContext) -> None:
    if auth.auth_method == "api_key":
        credential = db.scalar(
            select(APIKey)
            .where(APIKey.id == auth.api_key_id, APIKey.user_id == auth.user_id)
            .with_for_update()
        )
        now = datetime.now(timezone.utc)
        if (
            credential is None
            or not credential.is_active
            or credential.revoked_at is not None
            or (credential.expires_at is not None and credential.expires_at <= now)
        ):
            raise HTTPException(
                status_code=401,
                detail="Invalid or missing API key",
                headers={"WWW-Authenticate": "Bearer"},
            )
        return

    session = db.scalar(
        select(UserSession)
        .where(UserSession.id == auth.session_id, UserSession.user_id == auth.user_id)
        .with_for_update()
    )
    now = datetime.now(timezone.utc)
    if session is None or session.revoked_at is not None or session.expires_at <= now:
        raise HTTPException(status_code=401, detail="Invalid or expired session")


def get_inference_auth(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(
        bearer_scheme
    ),
    db: Session = Depends(get_db),
) -> AuthContext:

    if request.headers.get("Authorization") is not None:

        if credentials is None:
            raise HTTPException(
                status_code=401,
                detail="Invalid authorization header",
                headers={"WWW-Authenticate": "Bearer"},
            )

        api_key = get_current_api_key(
            credentials=credentials,
            db=db,
        )

        user = db.get(User, api_key.user_id)

        if user is None:
            raise HTTPException(
                status_code=401,
                detail="Invalid API key",
            )

        if user.status != UserStatus.ACTIVE:
            raise HTTPException(
                status_code=403,
                detail="Account is not active",
            )

        auth = AuthContext(
            user_id=user.id,
            api_key_id=api_key.id,
            auth_method="api_key",
        )
        db.rollback()
        return auth


    session = get_current_session(
        request=request,
        db=db,
    )

    user = get_current_user(
        session=session,
        db=db,
    )

    auth = AuthContext(
        user_id=user.id,
        session_id=session.id,
    )
    db.rollback()
    return auth
