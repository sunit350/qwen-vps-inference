from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.orm import Session

from database.connection import get_db
from database.models import User, UserSession
from gateway.auth.dependencies import get_current_session, get_current_user
from gateway.auth.inference_auth import AuthContext
from gateway.experiments import service
from gateway.experiments.schemas import ExperimentInput, ExperimentPlan


def _session(
    response: Response,
    user: User = Depends(get_current_user),
    session: UserSession = Depends(get_current_session),
    db: Session = Depends(get_db),
) -> AuthContext:
    response.headers["Cache-Control"] = "private, no-store"
    auth = AuthContext(user_id=user.id, session_id=session.id)
    db.rollback()
    return auth


router = APIRouter(prefix="/experiments", tags=["Experiments"])


@router.post("", status_code=201)
def create(plan: ExperimentPlan, auth: AuthContext = Depends(_session)):
    return service.create(auth, plan)


@router.get("")
def list_owned(
    limit: int = Query(20, ge=1, le=50),
    offset: int = Query(0, ge=0, le=2_147_483_647),
    auth: AuthContext = Depends(_session),
):
    return service.list_owned(auth.user_id, limit, offset)


@router.get("/{experiment_id}")
def detail(experiment_id: UUID, auth: AuthContext = Depends(_session)):
    return service.detail(experiment_id, auth.user_id)


@router.post("/{experiment_id}/run")
async def run(
    experiment_id: UUID, inputs: ExperimentInput, auth: AuthContext = Depends(_session),
):
    return await service.run(experiment_id, auth, inputs)


@router.post("/{experiment_id}/cancel")
def cancel(experiment_id: UUID, auth: AuthContext = Depends(_session)):
    return service.cancel(experiment_id, auth.user_id)
