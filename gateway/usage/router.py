from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.orm import Session

from database.connection import get_db
from database.models import User
from gateway.auth.dependencies import get_current_user, require_admin
from gateway.usage import reporting
from gateway.usage.schemas import (
    AdminHistoryFilters,
    AdminStatisticsFilters,
    HistoryFilters,
    RequestHistory,
    StatisticsFilters,
    UsageStatistics,
)


def _prevent_caching(response: Response) -> None:
    response.headers["Cache-Control"] = "private, no-store"


router = APIRouter(
    prefix="/usage", tags=["Usage"], dependencies=[Depends(_prevent_caching)],
)
admin_router = APIRouter(
    prefix="/admin/usage", tags=["Administration"],
    dependencies=[Depends(require_admin), Depends(_prevent_caching)],
)


def _check_target(db: Session, user_id: UUID | None) -> None:
    if user_id is not None and db.get(User, user_id) is None:
        raise HTTPException(404, "User not found")


def _begin_statistics_snapshot(db: Session) -> None:
    # End the authentication read transaction before opening a consistent report snapshot.
    db.rollback()
    db.connection(execution_options={"isolation_level": "REPEATABLE READ"})


@router.get("/requests", response_model=RequestHistory)
def own_requests(
    filters: Annotated[HistoryFilters, Query()],
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return reporting.history(db, filters, user.id)


@router.get("/statistics", response_model=UsageStatistics)
def own_statistics(
    filters: Annotated[StatisticsFilters, Query()],
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    user_id = user.id
    _begin_statistics_snapshot(db)
    return reporting.statistics(db, filters, user_id)


@admin_router.get("/requests", response_model=RequestHistory)
def admin_requests(
    filters: Annotated[AdminHistoryFilters, Query()],
    db: Session = Depends(get_db),
):
    _check_target(db, filters.user_id)
    return reporting.history(db, filters, filters.user_id)


@admin_router.get("/statistics", response_model=UsageStatistics)
def admin_statistics(
    filters: Annotated[AdminStatisticsFilters, Query()],
    db: Session = Depends(get_db),
):
    _begin_statistics_snapshot(db)
    _check_target(db, filters.user_id)
    return reporting.statistics(db, filters, filters.user_id)
