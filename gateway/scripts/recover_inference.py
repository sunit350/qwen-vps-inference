"""Reconcile outstanding attempts after the gateway is stopped and the provider is idle."""

import argparse

from sqlalchemy import func, update

from database.connection import SessionLocal
from database.models import InferenceAttempt, RequestStatus, UsageEvent
from gateway.inference.admission import lock_admission
from gateway.providers.openai import OPENAI_PROVIDER
from gateway.registry.service import LOCAL_PROVIDER


def recover_stopped_gateway(provider: str = LOCAL_PROVIDER) -> int:
    with SessionLocal.begin() as db:
        lock_admission(db)
        now = db.scalar(func.clock_timestamp().select())
        recovered_ids = (
            update(InferenceAttempt)
            .where(InferenceAttempt.released_at.is_(None), InferenceAttempt.provider == provider)
            .values(released_at=now)
            .returning(InferenceAttempt.id)
            .cte("recovered_attempts")
        )
        failed_usage = (
            update(UsageEvent)
            .where(
                UsageEvent.request_id == recovered_ids.c.id,
                UsageEvent.status == RequestStatus.RUNNING,
            )
            .values(
                status=RequestStatus.FAILED,
                error_code="GATEWAY_RECOVERY",
                completed_at=now,
            )
            .returning(UsageEvent.request_id)
            .cte("failed_usage")
        )
        return db.scalar(
            func.count().select().select_from(recovered_ids).add_cte(failed_usage)
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", choices=(LOCAL_PROVIDER, OPENAI_PROVIDER), default=LOCAL_PROVIDER)
    parser.add_argument("--confirm-gateway-stopped-and-backend-idle", action="store_true")
    args = parser.parse_args()
    if not args.confirm_gateway_stopped_and_backend_idle:
        parser.error("Stop every gateway worker and confirm the backend is idle first")
    count = recover_stopped_gateway(args.provider)
    print(f"Released {count} outstanding inference attempts.")


if __name__ == "__main__":
    main()
