from datetime import timedelta, timezone
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, model_validator
from sqlalchemy import delete, exists, func, select
from sqlalchemy.orm import Session

from database.connection import get_db
from database.models import AdminAuditLog, Experiment, InferenceAttempt, RequestStatus, UsageEvent, User
from gateway.auth.dependencies import get_current_user, require_admin
from gateway.usage import reporting
from gateway.usage.accounting import quota_period_starts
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
    return reporting.statistics(db, filters, filters.user_id, include_distinct_users=True)


class HistoryCleanupRange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start: AwareDatetime
    before: AwareDatetime

    @model_validator(mode="after")
    def check_range(self):
        if self.start >= self.before:
            raise ValueError("The start must be earlier than the end")
        return self


def _cleanup_conditions(db: Session, window: HistoryCleanupRange):
    now = db.scalar(select(func.clock_timestamp()))
    _, month_start = quota_period_starts(now)
    cutoff = min(month_start, now - timedelta(minutes=1))
    if window.before > cutoff:
        raise HTTPException(422, f"Choose an end at or before {cutoff.isoformat()} to preserve active quotas")
    return (
        UsageEvent.started_at >= window.start,
        UsageEvent.started_at < window.before,
        UsageEvent.status.in_((RequestStatus.SUCCESS, RequestStatus.FAILED)),
        ~exists().where(InferenceAttempt.id == UsageEvent.request_id, InferenceAttempt.released_at.is_(None)),
        ~exists().where(Experiment.user_id == UsageEvent.user_id, Experiment.status.in_(("running", "cancelling"))),
    )


@admin_router.post("/history-cleanup/preview")
def preview_history_cleanup(window: HistoryCleanupRange, db: Session = Depends(get_db)):
    count = db.scalar(select(func.count()).select_from(UsageEvent).where(*_cleanup_conditions(db, window)))
    return {"eligible": count}


@admin_router.post("/history-cleanup")
def delete_history(window: HistoryCleanupRange, admin: User = Depends(require_admin),
                   db: Session = Depends(get_db)):
    deleted = db.execute(delete(UsageEvent).where(*_cleanup_conditions(db, window))).rowcount
    db.add(AdminAuditLog(
        admin_id=admin.id, action="usage.history_deleted",
        new_values={
            "start": window.start.astimezone(timezone.utc).isoformat(),
            "before": window.before.astimezone(timezone.utc).isoformat(),
            "deleted": deleted,
        },
    ))
    db.commit()
    return {"deleted": deleted}
