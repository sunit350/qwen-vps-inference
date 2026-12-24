from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session

from database.connection import get_db
from database.models import User

from gateway.auth.demo import get_private_account
import uuid

from gateway.api_keys.service import revoke_api_key

from gateway.api_keys.schemas import (
    APIKeyCreate,
    APIKeyResponse,
    APIKeyCreatedResponse,
    APIKeyListResponse,
)

from gateway.api_keys.service import (
    create_api_key,
    list_api_keys,
)


router = APIRouter(
    prefix="/auth/api-keys",
    tags=["API Keys"],
)


@router.post(
    "",
    response_model=APIKeyCreatedResponse,
    status_code=201,
)
def generate_key(
    request: APIKeyCreate,
    response: Response,
    user: User = Depends(get_private_account),
    db: Session = Depends(get_db),
):

    api_key, raw_key = create_api_key(
        db=db,
        user=user,
        request=request,
    )

    key_data = APIKeyResponse.model_validate(
        api_key
    ).model_dump()

    response.headers["Cache-Control"] = "no-store"

    return APIKeyCreatedResponse(
        **key_data,
        api_key=raw_key,
    )


@router.get(
    "",
    response_model=APIKeyListResponse,
)
def get_keys(
    user: User = Depends(get_private_account),
    db: Session = Depends(get_db),
):

    keys = list_api_keys(
        db=db,
        user=user,
    )

    return APIKeyListResponse(
        total=len(keys),
        keys=[
            APIKeyResponse.model_validate(key)
            for key in keys
        ],
    )

@router.delete(
    "/{key_id}",
    response_model=APIKeyResponse,
)
def revoke_own_key(
    key_id: uuid.UUID,
    user: User = Depends(get_private_account),
    db: Session = Depends(get_db),
):

    api_key = revoke_api_key(
        db=db,
        user=user,
        key_id=key_id,
    )

    return APIKeyResponse.model_validate(api_key)
