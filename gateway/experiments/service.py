import asyncio
import json
import logging
from datetime import timedelta
from statistics import mean
from uuid import UUID

import anyio
from fastapi import HTTPException
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from database.connection import SessionLocal
from database.models import Experiment, UsageEvent
from gateway.auth.inference_auth import AuthContext
from gateway.experiments.schemas import ExperimentInput, ExperimentPlan
from gateway.inference.service import execute_inference
from gateway.quotas.service import validate_inference_permissions
from gateway.registry.service import lock_inference_model, validate_model_output
from gateway.schemas import GenerationParameters, InferenceRequest, InferenceTelemetry
from gateway.usage.accounting import charged_token_count


logger = logging.getLogger(__name__)
ACTIVE = ("running", "cancelling")


def _lock_experiments(db: Session) -> None:
    db.execute(select(func.pg_advisory_xact_lock(834619204574)))


def _expire(db: Session) -> None:
    db.execute(
        update(Experiment).where(
            Experiment.status.in_(ACTIVE), Experiment.deadline_at <= func.now(),
        ).values(status="timed_out", finished_at=func.now())
    )


def _owned(db: Session, experiment_id: UUID, user_id: UUID, *, lock: bool = False) -> Experiment:
    query = select(Experiment).where(Experiment.id == experiment_id, Experiment.user_id == user_id)
    if lock:
        query = query.with_for_update()
    experiment = db.scalar(query)
    if experiment is None:
        raise HTTPException(404, "Experiment not found")
    return experiment


def _metadata(experiment: Experiment) -> dict:
    return {
        "id": experiment.id, "status": experiment.status, "config": experiment.config,
        "created_at": experiment.created_at, "deadline_at": experiment.deadline_at,
        "finished_at": experiment.finished_at, "planned_trials": len(experiment.trials),
    }


def create(auth: AuthContext, plan: ExperimentPlan) -> dict:
    trials = plan.expand()
    max_output = max(trial["parameters"]["max_tokens"] for trial in trials)
    with SessionLocal.begin() as db:
        _lock_experiments(db)
        drafts = db.scalar(select(func.count()).select_from(Experiment).where(
            Experiment.user_id == auth.user_id, Experiment.status == "pending",
        ))
        if drafts >= 10:
            raise HTTPException(429, "Too many pending experiments")
        for model_id in sorted(plan.models):
            model = lock_inference_model(db, "local", model_id)
            validate_inference_permissions(db, auth, InferenceRequest(
                model=model_id, prompt=" ", parameters=GenerationParameters(max_tokens=max_output),
            ))
            validate_model_output(model, max_output)
        experiment = Experiment(
            user_id=auth.user_id, status="pending", config=plan.model_dump(mode="json"), trials=trials,
        )
        db.add(experiment)
        db.flush()
        return _metadata(experiment)


def list_owned(user_id: UUID, limit: int, offset: int) -> list[dict]:
    with SessionLocal.begin() as db:
        _expire(db)
        rows = db.scalars(select(Experiment).where(Experiment.user_id == user_id)
                          .order_by(Experiment.created_at.desc(), Experiment.id.desc()).limit(limit).offset(offset))
        return [_metadata(row) for row in rows]


def detail(experiment_id: UUID, user_id: UUID) -> dict:
    with SessionLocal.begin() as db:
        _expire(db)
        experiment = _owned(db, experiment_id, user_id)
        ids = [UUID(trial["request_id"]) for trial in experiment.trials]
        billed = {
            str(event.request_id): (event, charge)
            for event, charge in db.execute(select(UsageEvent, charged_token_count()).where(
                UsageEvent.request_id.in_(ids), UsageEvent.user_id == user_id,
            ))
        }
        trials = []
        groups = {}
        used_tokens = 0
        token_usage_unknown = False
        for spec in experiment.trials:
            trial = dict(spec)
            entry = billed.get(spec["request_id"])
            if entry is not None:
                event, charge = entry
                used_tokens += charge or 0
                token_usage_unknown |= charge is None
                trial.update(
                    usage_request_id=event.request_id,
                    charged_tokens=charge,
                    actual_tokens=event.total_tokens,
                    reserved_tokens=event.reserved_total_tokens,
                    metrics=InferenceTelemetry.model_validate(event, from_attributes=True).model_dump(),
                )
            if experiment.status not in (*ACTIVE, "pending"):
                if trial["status"] == "pending":
                    trial["status"] = "skipped"
                elif trial["status"] == "running":
                    trial["status"] = "interrupted"
            trials.append(trial)
            if not spec["warmup"]:
                groups.setdefault((spec["model"], spec["variant"], spec["cache_mode"]), []).append(trial)

        comparisons = []
        for (model, variant, mode), samples in groups.items():
            succeeded = [sample for sample in samples if sample["status"] == "succeeded"]
            metrics = [sample.get("metrics", {}) for sample in succeeded]
            measurements = {}
            for name in ("total_latency_ms", "tokens_per_second", "cached_input_tokens"):
                values = [metric[name] for metric in metrics if metric.get(name) is not None]
                measurements[name] = {"mean": mean(values) if values else None, "samples": len(values)}
            comparisons.append({
                "model": model, "variant": variant, "cache_mode": mode, "parameters": samples[0]["parameters"],
                "planned_samples": len(samples), "succeeded": len(succeeded),
                "evaluated": sum(sample["quality_passed"] is not None for sample in succeeded),
                "passed": sum(sample["quality_passed"] is True for sample in succeeded),
                "metrics": measurements,
            })
        return {
            **_metadata(experiment), "trials": trials, "comparisons": comparisons,
            "charged_tokens": None if token_usage_unknown else used_tokens,
        }


def _claim(experiment_id: UUID, user_id: UUID, has_expected: bool) -> tuple[dict, list[dict]]:
    with SessionLocal.begin() as db:
        _lock_experiments(db)
        _expire(db)
        experiment = _owned(db, experiment_id, user_id, lock=True)
        if experiment.status != "pending":
            raise HTTPException(409, "Only pending experiments can run")
        if (experiment.config["evaluation"] in ("exact", "contains")) != has_expected:
            raise HTTPException(422, "Provide expected text only for exact or contains evaluations")
        active = select(func.count()).select_from(Experiment).where(Experiment.status.in_(ACTIVE))
        if db.scalar(active.where(Experiment.user_id == user_id)):
            raise HTTPException(409, "Another experiment is already running for this user")
        if db.scalar(active) >= 4:
            raise HTTPException(429, "Experiment concurrency limit reached")
        now = db.scalar(select(func.now()))
        experiment.status = "running"
        experiment.deadline_at = now + timedelta(seconds=experiment.config["timeout_seconds"])
        return experiment.config, experiment.trials


def cancel(experiment_id: UUID, user_id: UUID) -> dict:
    with SessionLocal.begin() as db:
        _expire(db)
        experiment = _owned(db, experiment_id, user_id, lock=True)
        if experiment.status == "pending":
            experiment.status = "cancelled"
            experiment.finished_at = db.scalar(select(func.now()))
        elif experiment.status == "running":
            experiment.status = "cancelling"
        return _metadata(experiment)


def _trial_state(experiment_id: UUID, user_id: UUID, index: int, status: str, **fields) -> bool:
    with SessionLocal.begin() as db:
        experiment = _owned(db, experiment_id, user_id, lock=True)
        if experiment.status not in ACTIVE or (status == "running" and experiment.status != "running"):
            return False
        if status == "running" and experiment.deadline_at <= db.scalar(select(func.now())):
            return False
        trials = list(experiment.trials)
        trials[index] = {**trials[index], "status": status, **fields}
        experiment.trials = trials
        return True


def _finish(experiment_id: UUID, user_id: UUID, status: str) -> None:
    with SessionLocal.begin() as db:
        experiment = _owned(db, experiment_id, user_id, lock=True)
        if experiment.status in ACTIVE:
            experiment.status = "cancelled" if experiment.status == "cancelling" else status
            experiment.finished_at = db.scalar(select(func.now()))


def _charge(request_id: UUID) -> int | None:
    with SessionLocal() as db:
        return db.scalar(select(charged_token_count()).where(UsageEvent.request_id == request_id))


def _evaluate(mode: str, answer: str, expected: str | None) -> bool | None:
    if mode == "exact":
        return expected is not None and answer.strip() == expected.strip()
    if mode == "contains":
        return expected is not None and expected in answer
    if mode == "json_object":
        def invalid_constant(_value):
            raise ValueError

        try:
            return isinstance(json.loads(answer, parse_constant=invalid_constant), dict)
        except (ValueError, RecursionError):
            return False
    return None


async def run(experiment_id: UUID, auth: AuthContext, inputs: ExperimentInput) -> dict:
    config, trials = await run_in_threadpool(_claim, experiment_id, auth.user_id, inputs.expected is not None)
    remaining = config["max_total_tokens"]
    status = "completed"
    try:
        with anyio.fail_after(config["timeout_seconds"]):
            for index, trial in enumerate(trials):
                if not await run_in_threadpool(_trial_state, experiment_id, auth.user_id, index, "running"):
                    status = "timed_out"
                    break
                request_id = UUID(trial["request_id"])
                request = InferenceRequest(
                    model=trial["model"], prompt=inputs.prompt,
                    parameters=GenerationParameters.model_validate(trial["parameters"]),
                    cache_prompt={"cold": False, "warm": True}.get(trial["cache_mode"]),
                    json_output=config["json_output"],
                )
                try:
                    response = await execute_inference(request, auth, request_id=request_id, token_budget=remaining)
                except HTTPException as error:
                    budget_exhausted = error.status_code == 422 and error.detail == "Experiment token budget exhausted"
                    await run_in_threadpool(
                        _trial_state, experiment_id, auth.user_id, index, "failed",
                        http_status=error.status_code, error="token_budget" if budget_exhausted else "inference_failed",
                    )
                    status = "budget_exhausted" if budget_exhausted else "failed"
                    break
                charge = await run_in_threadpool(_charge, request_id)
                quality = None if trial["warmup"] else _evaluate(config["evaluation"], response.answer, inputs.expected)
                await run_in_threadpool(
                    _trial_state, experiment_id, auth.user_id, index, "succeeded", quality_passed=quality,
                )
                if charge is None or charge > remaining:
                    status = "budget_exhausted"
                    break
                remaining -= charge
    except TimeoutError:
        status = "timed_out"
    except asyncio.CancelledError:
        status = "interrupted"
        raise
    except Exception:
        status = "failed"
        logger.error("Experiment execution failed for %s", experiment_id)
    finally:
        with anyio.CancelScope(shield=True):
            await run_in_threadpool(_finish, experiment_id, auth.user_id, status)
    return await run_in_threadpool(detail, experiment_id, auth.user_id)
