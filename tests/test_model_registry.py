import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, insert, select

from database.models import RegisteredModel
from gateway.inference.service import local_provider
from gateway.main import app
from gateway.registry.service import apply_local_snapshot
from tests.test_inference_integration import (
    MODEL,
    inference_payload,
    mocked_provider,
    update_limits,
)


ALIASES = {
    "fast": MODEL,
    "general": "qwen3-1.7b-q4_k_m",
    "coding": "qwen2.5-coder-1.5b-q4_k_m",
    "reasoning": "deepseek-r1-distill-qwen-1.5b-q4_k_m",
    "advanced": "qwen3-8b-q4_k_m",
}
NEW_MODEL = "local-library/custom-gguf"


@pytest.fixture
def restore_registry(integration_db):
    table = RegisteredModel.__table__
    snapshot = integration_db.execute(select(table)).mappings().all()
    integration_db.rollback()
    yield
    integration_db.rollback()
    integration_db.execute(delete(table))
    integration_db.execute(insert(table), [dict(row) for row in snapshot])
    integration_db.commit()


def test_seeded_registry_preserves_aliases_and_permissions(admin_client, authenticated_user):
    response = admin_client.get("/admin/models")
    assert response.status_code == 200
    entries = [entry for entry in response.json() if entry["provider"] == "local"]
    assert {row["task_alias"]: row["model_id"] for row in entries} == ALIASES
    assert all(row["enabled"] and row["available"] for row in entries)
    assert all(row["context_tokens"] == 2048 for row in entries)
    catalog = authenticated_user.get("/models").json()
    assert catalog["available_tasks"] == ALIASES
    assert {row["model_id"] for row in catalog["models"]} == (
        set(ALIASES.values()) - {ALIASES["advanced"]}
    )


def test_admin_registry_requires_admin(client, authenticated_user, monkeypatch):
    def unexpected():
        pytest.fail("Unauthorized request reached discovery")

    monkeypatch.setattr(local_provider, "list_model_ids", unexpected)
    with TestClient(app) as anonymous:
        assert anonymous.post("/admin/models/sync").status_code == 401
    assert authenticated_user.get("/admin/models").status_code == 403
    assert authenticated_user.post("/admin/models/sync").status_code == 403
    assert authenticated_user.patch(
        f"/admin/models/local/{MODEL}", json={"enabled": False},
    ).status_code == 403


def test_discovery_enable_and_inference_limit_lifecycle(
    admin_client, authenticated_user, approved_user, restore_registry, mocked_provider, monkeypatch,
):
    discovered = set(ALIASES.values()) | {NEW_MODEL}
    monkeypatch.setattr(local_provider, "list_model_ids", lambda: discovered)
    endpoint = f"/admin/models/local/{NEW_MODEL}"

    for _ in range(2):
        response = admin_client.post("/admin/models/sync")
        assert response.status_code == 200
        models = {entry["model_id"]: entry for entry in response.json()}
        assert len(response.json()) == len(discovered)
        assert models[NEW_MODEL]["available"] is True
        assert models[NEW_MODEL]["enabled"] is False
        assert models[NEW_MODEL]["context_tokens"] is None

    assert authenticated_user.post(
        "/v1/inference", json=inference_payload(model=NEW_MODEL),
    ).status_code == 403
    for changes in (
        {"enabled": True},
        {"context_tokens": 64, "max_output_tokens": 64},
        {"context_tokens": 2049, "max_output_tokens": 32},
        {"context_tokens": "64", "max_output_tokens": 32},
        {"enabled": None},
    ):
        assert admin_client.patch(endpoint, json=changes).status_code == 422
    assert admin_client.patch(
        f"/admin/models/other/{NEW_MODEL}", json={"enabled": False},
    ).status_code == 404

    response = admin_client.patch(
        endpoint, json={"enabled": True, "context_tokens": 64, "max_output_tokens": 48},
    )
    assert response.status_code == 200
    assert response.json()["provider"] == "local"
    payload = inference_payload(model=NEW_MODEL, max_tokens=44)
    denied = authenticated_user.post("/v1/inference", json=payload)
    assert denied.status_code == 403
    assert denied.json()["detail"] == "Access to this model is restricted"
    assert NEW_MODEL not in {
        row["model_id"] for row in authenticated_user.get("/models").json()["models"]
    }

    update_limits(admin_client, approved_user, allowed_models=[MODEL, NEW_MODEL])
    allowed = authenticated_user.post("/v1/inference", json=payload)
    assert allowed.status_code == 200
    assert (allowed.json()["provider"], allowed.json()["model"]) == ("local", NEW_MODEL)
    assert NEW_MODEL in {
        row["model_id"] for row in authenticated_user.get("/models").json()["models"]
    }
    over_context = authenticated_user.post(
        "/v1/inference", json=inference_payload(model=NEW_MODEL, max_tokens=45),
    )
    assert over_context.status_code == 400
    assert "context" in over_context.json()["detail"]

    async def unexpected(request):
        pytest.fail("Unavailable, disabled or oversized request reached tokenization")

    monkeypatch.setattr(local_provider, "count_input_tokens", unexpected)
    over_output = authenticated_user.post(
        "/v1/inference", json=inference_payload(model=NEW_MODEL, max_tokens=49),
    )
    assert over_output.status_code == 400
    assert "output limit" in over_output.json()["detail"]

    discovered.remove(NEW_MODEL)
    synced = admin_client.post("/admin/models/sync")
    assert synced.status_code == 200
    missing = next(entry for entry in synced.json() if entry["model_id"] == NEW_MODEL)
    assert (missing["available"], missing["enabled"], missing["context_tokens"]) == (
        False, True, 64,
    )
    assert authenticated_user.post("/v1/inference", json=payload).status_code == 503

    assert admin_client.patch(endpoint, json={"enabled": False}).status_code == 200
    discovered.add(NEW_MODEL)
    assert admin_client.post("/admin/models/sync").status_code == 200
    assert authenticated_user.post("/v1/inference", json=payload).status_code == 403


@pytest.mark.parametrize("error, expected", [
    (ValueError("Invalid snapshot"), 502),
    (httpx.ReadTimeout("Backend timeout"), 504),
])
def test_failed_discovery_preserves_registry(admin_client, monkeypatch, error, expected):
    def fail():
        raise error

    before = admin_client.get("/admin/models").json()
    monkeypatch.setattr(local_provider, "list_model_ids", fail)
    assert admin_client.post("/admin/models/sync").status_code == expected
    assert admin_client.get("/admin/models").json() == before


def test_older_sync_cannot_overwrite_newer_snapshot(integration_db, restore_registry):
    now = integration_db.scalar(select(func.clock_timestamp()))
    apply_local_snapshot(integration_db, {MODEL}, now)
    integration_db.commit()
    apply_local_snapshot(integration_db, {NEW_MODEL}, now - timedelta(seconds=1))
    integration_db.commit()
    assert integration_db.get(RegisteredModel, ("local", NEW_MODEL)) is None
    assert integration_db.get(RegisteredModel, ("local", MODEL)).available


def test_model_disabled_during_tokenization_cannot_generate(
    admin_client, authenticated_user, restore_registry, monkeypatch,
):
    entered, finish = Event(), Event()

    async def tokenize(request):
        entered.set()
        assert await asyncio.to_thread(finish.wait, 10)
        return 20

    async def generate(request):
        pytest.fail("Disabled model reached generation")

    monkeypatch.setattr(local_provider, "count_input_tokens", tokenize)
    monkeypatch.setattr(local_provider, "generate", generate)
    with ThreadPoolExecutor(max_workers=1) as executor:
        pending = executor.submit(
            authenticated_user.post, "/v1/inference", json=inference_payload(),
        )
        try:
            assert entered.wait(10)
            assert admin_client.patch(
                f"/admin/models/local/{MODEL}", json={"enabled": False},
            ).status_code == 200
        finally:
            finish.set()
        response = pending.result(timeout=10)
    assert response.status_code == 403
    assert response.json()["detail"] == "Model is disabled"


def test_chat_alias_uses_model_output_limit(
    admin_client, authenticated_user, restore_registry, mocked_provider,
):
    assert admin_client.patch(
        f"/admin/models/local/{ALIASES['general']}",
        json={"context_tokens": 64, "max_output_tokens": 32},
    ).status_code == 200
    response = authenticated_user.post(
        "/chat", json={"task_type": "general", "message": "Hello"},
    )
    assert response.status_code == 200
    assert response.json()["model"] == ALIASES["general"]
