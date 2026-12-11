import secrets

from datetime import datetime, timezone

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Request,
    Response,
    status,
)

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from database.connection import get_db

from database.models import (
    User,
    UserRole,
    UserStatus,
    UserLimit,
    UserSession,
)

from gateway.auth.schemas import (
    RegisterRequest,
    RegisterResponse,
    LoginRequest,
    LoginResponse,
    UserResponse,
    MessageResponse,
    ChangePasswordRequest,
)

from gateway.security.passwords import (
    hash_password,
    verify_password,
    needs_rehash,
)

from gateway.security.sessions import (
    generate_session_token,
    set_session_cookie,
    clear_session_cookie,
)

from gateway.auth.dependencies import (
    get_current_user,
    get_current_session,
)
from gateway.auth.inference_auth import AuthContext, validate_inference_credential
from gateway.security.login_throttle import admit_login
router = APIRouter(
    prefix="/auth",
    tags=["Authentication"],
)


DUMMY_PASSWORD_HASH = hash_password(
    secrets.token_urlsafe(32)
)


def build_user_response(user: User) -> UserResponse:
    return UserResponse(
        user_id=user.id,
        email=user.email,
        full_name=user.full_name,
        role=user.role.value,
        status=user.status.value,
        created_at=user.created_at,
    )


@router.post(
    "/login",
    response_model=LoginResponse,
)
def login(
    request: LoginRequest,
    http_request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    admit_login(http_request.client.host if http_request.client else "unknown", request.email)
    user = db.scalar(
        select(User).where(
            User.email == request.email
        )
    )

    user_id = user.id if user is not None else None
    stored_hash = (
        user.password_hash
        if user is not None
        else DUMMY_PASSWORD_HASH
    )
    db.rollback()

    valid_password = verify_password(
        request.password,
        stored_hash,
    )

    if user_id is None or not valid_password:
        raise HTTPException(
            status_code=401,
            detail="Invalid email or password",
        )

    replacement_hash = hash_password(request.password) if needs_rehash(stored_hash) else None
    user = db.scalar(select(User).where(User.id == user_id).with_for_update(key_share=True))
    if user is None or user.password_hash != stored_hash:
        raise HTTPException(401, "Invalid email or password")
    if user.status != UserStatus.ACTIVE:
        raise HTTPException(
            status_code=403,
            detail="Account is not active",
        )

    if replacement_hash is not None:
        user.password_hash = replacement_hash

    raw_token, token_hash, expires_at = (
        generate_session_token()
    )

    session = UserSession(
        user_id=user.id,
        token_hash=token_hash,
        expires_at=expires_at,
    )

    user.last_login_at = datetime.now(
        timezone.utc
    )

    db.add(session)
    db.commit()
    db.refresh(user)

    set_session_cookie(response, raw_token)

    return LoginResponse(
        message="Login successful",
        user=build_user_response(user),
        expires_at=expires_at,
    )


@router.post("/change-password", response_model=MessageResponse)
def change_password(
    request: ChangePasswordRequest,
    http_request: Request,
    response: Response,
    session: UserSession = Depends(get_current_session),
    current: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    auth = AuthContext(user_id=current.id, session_id=session.id)
    email, original_hash = current.email, current.password_hash
    db.rollback()
    admit_login(http_request.client.host if http_request.client else "unknown", email)
    if not verify_password(request.current_password, original_hash):
        raise HTTPException(401, "Current password is incorrect")
    if request.new_password == request.current_password:
        raise HTTPException(422, "Choose a different new password")
    new_hash = hash_password(request.new_password)
    user = db.scalar(select(User).where(User.id == auth.user_id).with_for_update(key_share=True))
    if user is None or user.status != UserStatus.ACTIVE or user.password_hash != original_hash:
        raise HTTPException(409, "Account changed during password rotation")
    validate_inference_credential(db, auth)

    user.password_hash = new_hash
    db.execute(update(UserSession).where(
        UserSession.user_id == user.id, UserSession.revoked_at.is_(None),
    ).values(revoked_at=datetime.now(timezone.utc)))
    raw_token, token_hash, expires_at = generate_session_token()
    db.add(UserSession(user_id=user.id, token_hash=token_hash, expires_at=expires_at))
    db.commit()
    set_session_cookie(response, raw_token)
    return MessageResponse(message="Password changed and previous sessions revoked")
@router.get(
    "/me",
    response_model=UserResponse,
)
def get_my_profile(
    user: User = Depends(get_current_user),
):
    return build_user_response(user)
@router.post(
    "/logout",
    response_model=MessageResponse,
)
def logout(
    response: Response,
    session: UserSession = Depends(
        get_current_session
    ),
    db: Session = Depends(get_db),
):
    session.revoked_at = datetime.now(
        timezone.utc
    )

    db.commit()

    clear_session_cookie(response)

    return MessageResponse(
        message="Logout successful"
    )
@router.post(
    "/logout-all",
    response_model=MessageResponse,
)
def logout_all(
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    db.execute(
        update(UserSession)
        .where(
            UserSession.user_id == user.id,
            UserSession.revoked_at.is_(None),
        )
        .values(
            revoked_at=datetime.now(timezone.utc)
        )
    )

    db.commit()

    clear_session_cookie(response)

    return MessageResponse(
        message="All sessions revoked"
    )



@router.post(
    "/register",
    response_model=RegisterResponse,
    status_code=status.HTTP_201_CREATED,
)
def register(
    request: RegisterRequest,
    db: Session = Depends(get_db),
):
    existing_user = db.scalar(
        select(User).where(
            User.email == request.email
        )
    )

    if existing_user:
        raise HTTPException(
            status_code=409,
            detail="Unable to register this account",
        )

    user = User(
        email=request.email,
        full_name=request.full_name,
        password_hash=hash_password(
            request.password
        ),
        role=UserRole.USER,
        status=UserStatus.PENDING,
    )

    try:
        db.add(user)
        db.flush()

        limits = UserLimit(
            user_id=user.id
        )

        db.add(limits)
        db.commit()
        db.refresh(user)

    except IntegrityError:
        db.rollback()

        raise HTTPException(
            status_code=409,
            detail="Unable to register this account",
        )

    return RegisterResponse(
        user_id=user.id,
        email=user.email,
        full_name=user.full_name,
        status=user.status.value,
        created_at=user.created_at,
        message=(
            "Registration successful. "
            "Awaiting administrator approval."
        ),
    )
