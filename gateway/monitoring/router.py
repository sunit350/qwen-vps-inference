import hmac
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from prometheus_client import CONTENT_TYPE_LATEST, REGISTRY, generate_latest
from prometheus_client.core import GaugeMetricFamily
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from database.connection import SessionLocal, get_db
from database.models import InferenceAttempt, RegisteredModel, RequestStatus, UsageEvent
from gateway.auth.dependencies import require_admin
from gateway.inference.admission import LOCAL_GLOBAL_CONCURRENCY, OPENAI_GLOBAL_CONCURRENCY
from gateway.providers.llamacpp import LlamaCppProvider


router = APIRouter()


class CapacityCollector:
    def describe(self):
        yield GaugeMetricFamily("gateway_capacity_collection_success", "Whether PostgreSQL capacity collection succeeded.")
        yield GaugeMetricFamily("gateway_capacity_occupied", "Occupied provider slots including uncertain attempts.", labels=["provider"])
        yield GaugeMetricFamily("gateway_capacity_limit", "Configured global provider capacity.", labels=["provider"])

    def collect(self):
        success, occupied, limits = self.describe()
        configured = {"local": LOCAL_GLOBAL_CONCURRENCY, "openai": OPENAI_GLOBAL_CONCURRENCY}
        for provider, limit in configured.items():
            limits.add_metric([provider], limit)
        yield limits
        try:
            with SessionLocal() as db:
                counts = dict(db.execute(select(InferenceAttempt.provider, func.count()).where(
                    InferenceAttempt.released_at.is_(None),
                ).group_by(InferenceAttempt.provider)).all())
        except SQLAlchemyError:
            success.add_metric([], 0)
        else:
            success.add_metric([], 1)
            for provider in configured:
                occupied.add_metric([provider], counts.get(provider, 0))
            yield occupied
        yield success


REGISTRY.register(CapacityCollector())

HOST_MEMINFO = Path("/run/host-meminfo")
HOST_APP_FILESYSTEM = Path("/run/host-app-filesystem")
resource_provider = LlamaCppProvider()


@router.get("/admin/system/resources", dependencies=[Depends(require_admin)])
def host_resources(response: Response):
    response.headers["Cache-Control"] = "private, no-store"
    memory = None
    try:
        values = {}
        for line in HOST_MEMINFO.read_text(encoding="ascii").splitlines():
            name, _, value = line.partition(":")
            if name in {"MemTotal", "MemAvailable"}:
                amount, units = value.split()
                if units == "kB":
                    values[name] = int(amount) * 1024
        total, available = values["MemTotal"], values["MemAvailable"]
        if total > 0 and 0 <= available <= total:
            memory = {"total_bytes": total, "used_bytes": total - available, "available_bytes": available}
    except (OSError, ValueError, KeyError):
        pass

    disk = None
    try:
        usage = shutil.disk_usage(HOST_APP_FILESYSTEM)
        if usage.total > 0:
            disk = {"total_bytes": usage.total, "used_bytes": usage.used, "available_bytes": usage.free}
    except OSError:
        pass
    return {"memory": memory, "disk": disk}


@router.get("/admin/system/models", dependencies=[Depends(require_admin)])
def live_models(response: Response, db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "private, no-store"
    registered = {
        (provider, model)
        for provider, model in db.execute(select(RegisteredModel.provider, RegisteredModel.model_id))
    }
    counts = {
        (provider, model): users
        for provider, model, users in db.execute(
            select(UsageEvent.provider, UsageEvent.model, func.count(func.distinct(UsageEvent.user_id)))
            .where(UsageEvent.status == RequestStatus.RUNNING)
            .group_by(UsageEvent.provider, UsageEvent.model)
        )
    }
    db.rollback()
    try:
        resources = resource_provider.model_resources()
    except (httpx.HTTPError, ValueError):
        resources = {}
    return {
        "sampled_at": datetime.now(timezone.utc),
        "items": [
            {
                "provider": provider,
                "model": model,
                "active_users": counts.get((provider, model), 0),
                "status": resources.get(model, {}).get("status", "unavailable") if provider == "local" else "external",
                "allocated_host_bytes": resources.get(model, {}).get("allocated_host_bytes") if provider == "local" else None,
            }
            for provider, model in sorted(registered | counts.keys())
        ],
    }


@router.get("/internal/metrics", include_in_schema=False)
def gateway_metrics(request: Request):
    token_file = os.getenv("GATEWAY_METRICS_TOKEN_FILE")
    if not token_file:
        raise HTTPException(404, "Not found")
    headers = {"Cache-Control": "no-store"}
    try:
        token = Path(token_file).read_bytes().strip()
    except OSError:
        raise HTTPException(503, "Metrics credentials unavailable", headers=headers) from None
    if not 32 <= len(token) <= 256 or not token.isascii() or any(byte <= 32 or byte == 127 for byte in token):
        raise HTTPException(503, "Metrics credentials unavailable", headers=headers)
    auth = request.headers.getlist("authorization")
    if len(auth) != 1 or not hmac.compare_digest(auth[0].encode("latin-1"), b"Bearer " + token):
        raise HTTPException(401, "Metrics authentication required", headers={**headers, "WWW-Authenticate": "Bearer"})
    return Response(generate_latest(), headers={**headers, "Content-Type": CONTENT_TYPE_LATEST})
