import os

from fastapi import Depends, HTTPException, Request

from database.models import User, UserRole
from gateway.auth.dependencies import get_current_user
from gateway.security.sessions import SESSION_COOKIE_NAME


DEMO_SESSION_PREFIX = "demo."


def demo_account_email() -> str:
    return os.getenv("DEMO_ACCOUNT_EMAIL", "").strip().lower()


def is_demo_account(user: User, request: Request | None = None) -> bool:
    # Call only after authenticating the cookie, whose full value is hashed.
    demo_session = request is not None and request.cookies.get(
        SESSION_COOKIE_NAME, "",
    ).startswith(DEMO_SESSION_PREFIX)
    return demo_session or (user.role == UserRole.USER and user.email == demo_account_email())


def reject_demo_account(user: User, request: Request) -> None:
    if is_demo_account(user, request):
        raise HTTPException(403, "This action is unavailable on the shared demo account")


def get_private_account(request: Request, user: User = Depends(get_current_user)) -> User:
    reject_demo_account(user, request)
    return user
