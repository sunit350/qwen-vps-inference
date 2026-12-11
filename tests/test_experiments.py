import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import UUID

import httpx
import pytest
from fastapi.testclient import TestClient

from database.models import Experiment, UsageEvent
from gateway.inference.service import local_provider
from gateway.main import app
from gateway.scripts.recover_inference import recover_stopped_gateway
from tests.test_inference_integration import MODEL, mocked_provider, update_limits


def create(client, **settings):
    response = client.post("/experiments", json={"models": [MODEL], **settings})
    assert response.status_code == 201
    return response.json()["id"]


def test_sweep_and_comparison_preserve_only_metadata(
    authenticated_user, admin_client, approved_user, integration_db, mocked_provider, monkeypatch,
):
    update_limits(admin_client, approved_user, requests_per_minute=30)
    calls = []
    original = httpx.AsyncClient

    def handler(request):
        body = json.loads(request.content)
        calls.append(body)
        return httpx.Response(200, json={
            "choices": [{"message": {"content": '{"result": true}'}}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 5, "total_tokens": 25},
            "timings": {"cache_n": 12 if body["cache_prompt"] else 0},
        })

    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **options: original(transport=httpx.MockTransport(handler), **options),
    )
    monkeypatch.setattr(local_provider, "generate", type(local_provider).generate.__get__(local_provider))
    experiment_id = create(
        authenticated_user, models=[MODEL, "qwen3-1.7b-q4_k_m"],
        sweep={"temperature": [0.0, 0.5]}, cache_modes=["cold", "warm"],
        json_output=True, evaluation="json_object",
    )
    route = f"/experiments/{experiment_id}"
    denied = admin_client.get(route)
    assert denied.status_code == 404
    assert admin_client.post(f"{route}/run", json={"prompt": "Other account"}).status_code == 404
    response = authenticated_user.post(f"{route}/run", json={"prompt": "transient-marker"})
    assert response.status_code == 200
    report = response.json()
    assert report["status"] == "completed" and report["planned_trials"] == 12
    assert report["charged_tokens"] == 300
    assert len(report["comparisons"]) == 8
    assert sum(group["passed"] for group in report["comparisons"]) == 8
    assert all(trial["quality_passed"] is None for trial in report["trials"] if trial["warmup"])
    assert all(body["response_format"] == {"type": "json_object"} for body in calls)
    assert [body["cache_prompt"] for body in calls] == [False, True, True] * 4
    assert {body["temperature"] for body in calls} == {0.0, 0.5}
    assert {body["seed"] for body in calls} == {42}
    warm = [group for group in report["comparisons"] if group["cache_mode"] == "warm"]
    assert all(group["metrics"]["cached_input_tokens"]["mean"] == 12 for group in warm)
    row = integration_db.get(Experiment, UUID(experiment_id))
    assert "transient-marker" not in repr((row.config, row.trials))
    assert "transient-marker" not in response.text and '"result"' not in response.text
    assert len(authenticated_user.get("/experiments").json()) == 1
    assert authenticated_user.post(f"{route}/run", json={"prompt": "Repeat"}).status_code == 409


def test_experiment_bounds_and_token_budget(
    authenticated_user, integration_db, mocked_provider, monkeypatch,
):
    too_many = authenticated_user.post("/experiments", json={
        "models": [MODEL], "repeats": 4, "cache_modes": ["warm", "cold"],
        "sweep": {"top_k": [10, 20]},
    })
    assert too_many.status_code == 422
    oversized_output = authenticated_user.post("/experiments", json={
        "models": [MODEL], "parameters": {"max_tokens": 10}, "max_total_tokens": 9,
    })
    assert oversized_output.status_code == 422
    experiment_id = create(
        authenticated_user, parameters={"max_tokens": 10}, max_total_tokens=29, repeats=2,
    )

    async def unexpected(request):
        pytest.fail("A reservation exceeding the experiment budget reached generation")

    monkeypatch.setattr(local_provider, "generate", unexpected)
    response = authenticated_user.post(f"/experiments/{experiment_id}/run", json={"prompt": "Budget"})
    report = response.json()
    assert response.status_code == 200 and report["status"] == "budget_exhausted"
    assert report["charged_tokens"] == 0
    first, second = report["trials"]
    assert first["error"] == "token_budget" and second["status"] == "skipped"
    assert integration_db.get(UsageEvent, UUID(first["request_id"])) is None


def test_experiment_model_permissions_and_pending_cancellation(authenticated_user):
    with TestClient(app) as anonymous:
        assert anonymous.get("/experiments").status_code == 401
    unpermitted = authenticated_user.post("/experiments", json={"models": ["qwen3-8b-q4_k_m"]})
    assert unpermitted.status_code == 403
    unknown = authenticated_user.post("/experiments", json={"models": ["unknown-model"]})
    assert unknown.status_code == 400
    route = f"/experiments/{create(authenticated_user)}"
    assert authenticated_user.post(f"{route}/cancel").json()["status"] == "cancelled"
    assert authenticated_user.post(f"{route}/run", json={"prompt": "Cancelled"}).status_code == 409


def test_repeat_trials_budget_uses_reconciled_actual_usage(authenticated_user, mocked_provider):
    experiment_id = create(
        authenticated_user, parameters={"max_tokens": 16}, max_total_tokens=80, repeats=2,
    )
    run = authenticated_user.post(f"/experiments/{experiment_id}/run", json={"prompt": "Repeat"})
    assert run.status_code == 200
    report = run.json()
    assert report["status"] == "budget_exhausted"
    assert report["charged_tokens"] == 50
    assert report["trials"][0]["reserved_tokens"] == 36
    assert report["trials"][0]["actual_tokens"] == 50
    assert report["trials"][1]["error"] == "token_budget"


def test_cancel_active_job_finishes_current_trial_and_skips_remaining(
    authenticated_user, mocked_provider, monkeypatch,
):
    experiment_id = create(authenticated_user, repeats=2, evaluation="contains")
    route = f"/experiments/{experiment_id}"
    started, release = Event(), Event()
    original = local_provider.generate

    async def hold(request):
        started.set()
        assert await asyncio.to_thread(release.wait, 10)
        return await original(request)

    monkeypatch.setattr(local_provider, "generate", hold)
    cookies = dict(authenticated_user.cookies)
    with ThreadPoolExecutor(max_workers=1) as executor:
        running = executor.submit(
            authenticated_user.post, f"{route}/run",
            json={"prompt": "transient-input", "expected": "mocked"},
        )
        try:
            assert started.wait(10)
            with TestClient(app, cookies=cookies) as observer:
                assert observer.post(
                    f"{route}/run", json={"prompt": "Duplicate", "expected": "mocked"},
                ).status_code == 409
                assert observer.post(f"{route}/cancel").json()["status"] == "cancelling"
        finally:
            release.set()
        report = running.result(timeout=15).json()
    assert report["status"] == "cancelled"
    assert [trial["status"] for trial in report["trials"]] == ["succeeded", "skipped"]
    assert report["trials"][0]["quality_passed"] is True
    assert report["charged_tokens"] == 50


def test_timeout_keeps_uncertain_capacity(authenticated_user, mocked_provider, monkeypatch):
    experiment_id = create(authenticated_user, timeout_seconds=1, repeats=2)

    async def hold(request):
        await asyncio.Future()

    monkeypatch.setattr(local_provider, "generate", hold)
    try:
        result = authenticated_user.post(f"/experiments/{experiment_id}/run", json={"prompt": "Timeout"})
        assert result.status_code == 200
        report = result.json()
        assert report["status"] == "timed_out"
        assert report["trials"][0]["status"] == "interrupted"
        assert report["trials"][0]["charged_tokens"] == 148
        assert report["trials"][1]["status"] == "skipped"
    finally:
        assert recover_stopped_gateway() == 1
