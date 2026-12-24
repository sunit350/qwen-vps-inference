import os
import hashlib
import secrets

from datetime import datetime, timedelta, timezone
from fastapi import Response


SESSION_COOKIE_NAME = "llm_session"
SESSION_DURATION_HOURS = 24

COOKIE_SECURE = (
    os.getenv("PUBLIC_ORIGIN", "").startswith("https://")
    or os.getenv("COOKIE_SECURE", "true").lower() != "false"
)


def hash_session_token(token: str) -> str:
    return hashlib.sha256(
        token.encode("utf-8")
    ).hexdigest()


def generate_session_token(*, prefix: str = ""):
    raw_token = prefix + secrets.token_urlsafe(32)

    token_hash = hash_session_token(raw_token)

    expires_at = datetime.now(
        timezone.utc
    ) + timedelta(hours=SESSION_DURATION_HOURS)

    return raw_token, token_hash, expires_at


def set_session_cookie(
    response: Response,
    token: str,
):
    response.headers["Cache-Control"] = "no-store"
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=SESSION_DURATION_HOURS * 3600,
        httponly=True,
        secure=COOKIE_SECURE,
        samesite="lax",
        path="/",
    )


def clear_session_cookie(response: Response):
    response.headers["Cache-Control"] = "no-store"
    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        path="/",
        secure=COOKIE_SECURE,
        httponly=True,
        samesite="lax",
    )
