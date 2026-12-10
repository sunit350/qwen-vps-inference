from dataclasses import dataclass

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy.orm import Session
from uuid import UUID
from database.connection import get_db
from database.models import User, APIKey, UserStatus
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

        return AuthContext(
                user_id=user.id,
                api_key_id=api_key.id,
                auth_method="api_key",
            )


    session = get_current_session(
        request=request,
        db=db,
    )

    user = get_current_user(
        session=session,
        db=db,
    )

    return AuthContext(
        user_id=user.id,
        api_key_id=None,
        auth_method="session",
    )