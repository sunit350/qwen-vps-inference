import os
from datetime import timedelta
from hashlib import sha256
from math import ceil

from fastapi import HTTPException
from sqlalchemy import delete, func, select

from database.connection import SessionLocal
from database.models import LoginAttempt


LOGIN_SOURCE_LIMIT = int(os.getenv("LOGIN_SOURCE_LIMIT", "60"))
LOGIN_ACCOUNT_LIMIT = int(os.getenv("LOGIN_ACCOUNT_LIMIT", "10"))
WINDOW = timedelta(minutes=5)

if min(LOGIN_SOURCE_LIMIT, LOGIN_ACCOUNT_LIMIT) < 1:
    raise ValueError("Login throttle limits must be positive")


def admit_login(source: str, email: str) -> None:
    source_digest = sha256(source.encode()).hexdigest()
    account_digest = sha256(email.casefold().encode()).hexdigest()
    with SessionLocal.begin() as db:
        db.execute(select(func.pg_advisory_xact_lock(834619204575)))
        now = db.scalar(select(func.clock_timestamp()))
        cutoff = now - WINDOW
        retry = 0
        for column, value, limit in (
            (LoginAttempt.source_digest, source_digest, LOGIN_SOURCE_LIMIT),
            (LoginAttempt.account_digest, account_digest, LOGIN_ACCOUNT_LIMIT),
        ):
            blocking = db.scalar(select(LoginAttempt.attempted_at)
                                 .where(column == value, LoginAttempt.attempted_at > cutoff)
                                 .order_by(LoginAttempt.attempted_at.desc()).offset(limit - 1).limit(1))
            if blocking is not None:
                retry = max(retry, ceil((blocking + WINDOW - now).total_seconds()))
        if retry:
            raise HTTPException(429, "Too many login attempts", headers={"Retry-After": str(retry)})
        expired = select(LoginAttempt.id).where(LoginAttempt.attempted_at <= cutoff).order_by(
            LoginAttempt.attempted_at,
        ).limit(256)
        db.execute(delete(LoginAttempt).where(LoginAttempt.id.in_(expired)))
        db.add(LoginAttempt(source_digest=source_digest, account_digest=account_digest, attempted_at=now))
