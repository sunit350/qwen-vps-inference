from datetime import datetime, timezone

from fastapi import Depends, HTTPException
from fastapi.security import (
    HTTPBearer,
    HTTPAuthorizationCredentials,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from database.connection import get_db
from database.models import APIKey, User, UserStatus
from gateway.security.api_keys import hash_api_key


bearer_scheme = HTTPBearer(auto_error=False)


def get_current_api_key(
    credentials: HTTPAuthorizationCredentials | None = Depends(
        bearer_scheme
    ),
    db: Session = Depends(get_db),
) -> APIKey:

    unauthorized = HTTPException(
        status_code=401,
        detail="Invalid or missing API key",
        headers={"WWW-Authenticate": "Bearer"},
    )

    if credentials is None:
        raise unauthorized

    raw_key = credentials.credentials

    if not raw_key.startswith("llm_") or len(raw_key) > 128:
        raise unauthorized

    key_hash = hash_api_key(raw_key)

    api_key = db.scalar(
        select(APIKey).where(
            APIKey.key_hash == key_hash
        )
    )

    if api_key is None:
        raise unauthorized

    if not api_key.is_active or api_key.revoked_at is not None:
        raise unauthorized

    now = datetime.now(timezone.utc)

    if (
        api_key.expires_at is not None
        and api_key.expires_at <= now
    ):
        raise unauthorized

    user = db.get(User, api_key.user_id)

    if user is None:
        raise unauthorized

    if user.status != UserStatus.ACTIVE:
        raise HTTPException(
            status_code=403,
            detail="Account is not active",
        )

    api_key.last_used_at = now

    try:
        db.commit()
    except Exception:
        db.rollback()
        raise

    db.refresh(api_key)

    return api_key


def get_api_key_user(
    api_key: APIKey = Depends(get_current_api_key),
    db: Session = Depends(get_db),
) -> User:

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

    return user

    # llm_7jj7Al0A-5biTsd-W5XJRA7kIFvQGIitjStzYYOPNUc