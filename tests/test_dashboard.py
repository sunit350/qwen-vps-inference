from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from database.models import InferenceAttempt, RegisteredModel, RequestStatus, UsageEvent, User, UserLimit
from gateway.inference.service import local_provider
from tests.test_inference_integration import MODEL, update_limits
from tests.test_model_registry import ALIASES, restore_registry


def test_dashboard_shell_and_assets_are_same_origin(client):
    response = client.get("/dashboard")
    assert response.status_code == 200
    assert "Inference Workbench" in response.text
    assert "Skip to content" in response.text
    assert response.headers["Cache-Control"] == "no-store"
    assert "frame-ancestors 'none'" in response.headers["Content-Security-Policy"]
    for asset in ("dashboard.js", "dashboard.css", "ui.js", "workbench.js", "chat.js", "admin.js",
                  "experiments.js", "api-keys.js"):
        assert client.get(f"/dashboard/assets/{asset}").status_code == 200
    assert client.get("/dashboard/assets/../router.py").status_code == 404
    assert client.get("/usage/statistics").status_code == 401
    assert client.get("/admin/audit").status_code == 401


def test_audit_entries_are_admin_only_and_paginated(authenticated_user, approved_user, admin_client):
    user_id = approved_user["user_id"]
    assert authenticated_user.get("/admin/audit").status_code == 403
    update_limits(admin_client, approved_user, daily_request_limit=29, reason="Review request allowance")
    first = admin_client.get("/admin/audit", params={"target_user_id": user_id, "limit": 1})
    assert first.status_code == 200
    assert first.headers["Cache-Control"] == "private, no-store"
    page = first.json()
    entry, = page["items"]
    assert entry["action"] == "quota.updated"
    assert entry["target_user_id"] == user_id
    assert entry["new_values"] == {"daily_request_limit": 29}
    assert entry["reason"] == "Review request allowance"
    assert page["next_offset"] == 1
    second = admin_client.get("/admin/audit", params={"target_user_id": user_id, "limit": 1, "offset": 1})
    assert second.json()["items"][0]["action"] == "user.approved"
    assert second.json()["next_offset"] is None


def test_registry_changes_capture_before_after_and_admin_attribution(
    admin_client, integration_db, monkeypatch,
):
    row = integration_db.get(RegisteredModel, ("local", MODEL))
    original = row.max_output_tokens
    integration_db.rollback()
    endpoint = f"/admin/models/local/{MODEL}"
    changed = original - 1
    admin = admin_client.get("/auth/me").json()
    try:
        assert admin_client.patch(endpoint, json={"max_output_tokens": changed}).status_code == 200
        assert admin_client.patch(endpoint, json={"max_output_tokens": changed}).status_code == 200
        events = admin_client.get("/admin/audit", params={"limit": 5}).json()["items"]
        entries = [item for item in events if item["action"] == "registry.model_updated" and
                   item["admin_id"] == admin["user_id"]]
        entry, = entries
        assert entry["target_user_id"] is None
        assert entry["resource_provider"] == "local" and entry["resource_model_id"] == MODEL
        assert entry["previous_values"] == {"max_output_tokens": original}
        assert entry["new_values"] == {"max_output_tokens": changed}
    finally:
        assert admin_client.patch(endpoint, json={"max_output_tokens": original}).status_code == 200

    def fail():
        raise ValueError("Malformed response")

    before = admin_client.get("/admin/audit", params={"limit": 1}).json()
    monkeypatch.setattr(local_provider, "list_model_ids", fail)
    assert admin_client.post("/admin/models/sync").status_code == 502
    assert admin_client.get("/admin/audit", params={"limit": 1}).json() == before


def test_successful_registry_sync_records_inventory_size(admin_client, restore_registry, monkeypatch):
    monkeypatch.setattr(local_provider, "list_model_ids", lambda: set(ALIASES.values()))
    assert admin_client.post("/admin/models/sync").status_code == 200
    entry, = admin_client.get("/admin/audit", params={"limit": 1}).json()["items"]
    assert entry["action"] == "registry.synchronized"
    assert entry["resource_provider"] == "local"
    assert entry["new_values"] == {"discovered_models": len(ALIASES)}


def test_model_access_editor_can_distinguish_selectable_models(
    admin_client, authenticated_user, approved_user, restore_registry, monkeypatch,
):
    unavailable = ALIASES["reasoning"]
    disabled = ALIASES["coding"]
    ungranted = ALIASES["advanced"]
    update_limits(admin_client, approved_user, allowed_models=[MODEL, unavailable, disabled])
    monkeypatch.setattr(local_provider, "list_model_ids", lambda: set(ALIASES.values()) - {unavailable})
    assert admin_client.post("/admin/models/sync").status_code == 200
    assert admin_client.patch(f"/admin/models/local/{disabled}", json={"enabled": False}).status_code == 200

    registry = {row["model_id"]: row for row in admin_client.get("/admin/models").json()
                if row["provider"] == "local"}
    limits = admin_client.get(f'/admin/users/{approved_user["user_id"]}/limits').json()
    assert set(limits["allowed_models"]) == {MODEL, unavailable, disabled}
    assert registry[MODEL]["available"] and registry[MODEL]["enabled"]
    assert not registry[unavailable]["available"]
    assert registry[disabled]["available"] and not registry[disabled]["enabled"]
    assert registry[ungranted]["available"] and registry[ungranted]["enabled"]

    catalog = authenticated_user.get("/models").json()
    assert {row["model_id"] for row in catalog["models"] if row["provider"] == "local"} == {MODEL}


def test_admin_self_model_access_is_audited_and_updates_chat_catalog(
    admin_client, authenticated_user, monkeypatch, restore_registry,
):
    admin_id = admin_client.get("/auth/me").json()["user_id"]
    route = f"/admin/users/{admin_id}/limits"
    original = admin_client.get(route).json()
    monkeypatch.setattr(local_provider, "list_model_ids", lambda: set(ALIASES.values()))
    assert admin_client.post("/admin/models/sync").status_code == 200
    requested = [MODEL]
    assert authenticated_user.patch(route, json={"allowed_models": requested}).status_code == 403
    assert admin_client.patch(route, json={"allowed_models": ["unknown-model"]}).status_code == 400
    assert admin_client.patch(route, json={
        "allowed_models": requested, "daily_request_limit": 30,
    }).status_code == 403
    assert admin_client.patch(route, json={"allow_external_providers": True}).status_code == 403
    assert admin_client.get(route).json() == original

    update = {"allowed_models": requested, "reason": "Reduce my local Chat selection"}
    response = admin_client.patch(route, json=update)
    assert response.status_code == 200
    saved = response.json()
    assert saved == {**original, "allowed_models": requested, "updated_at": saved["updated_at"]}
    assert saved["updated_at"] != original["updated_at"]
    repeated = admin_client.patch(route, json=update)
    assert repeated.status_code == 200
    assert repeated.json() == saved

    catalog = admin_client.get("/models").json()["models"]
    assert [row["model_id"] for row in catalog if row["provider"] == "local"] == requested
    entry, = admin_client.get("/admin/audit", params={"target_user_id": admin_id}).json()["items"]
    assert entry["action"] == "model_access.updated"
    assert entry["admin_id"] == entry["target_user_id"] == admin_id
    assert entry["previous_values"] == {"allowed_models": original["allowed_models"]}
    assert entry["new_values"] == {"allowed_models": requested}
    assert entry["reason"] == update["reason"]


def test_admin_cannot_change_another_admin_model_access(admin_client, integration_db):
    current_id = UUID(admin_client.get("/auth/me").json()["user_id"])
    current = integration_db.get(User, current_id)
    other = User(
        email=f"other-admin-{uuid4().hex}@example.com",
        full_name="Other test admin",
        password_hash=current.password_hash,
        role=current.role,
        status=current.status,
    )
    integration_db.add(other)
    integration_db.flush()
    integration_db.add(UserLimit(user_id=other.id))
    integration_db.commit()
    route = f"/admin/users/{other.id}/limits"
    before = admin_client.get(route).json()
    assert admin_client.patch(route, json={"allowed_models": []}).status_code == 403
    assert admin_client.get(route).json() == before
    assert admin_client.get("/admin/audit", params={"target_user_id": str(other.id)}).json()["items"] == []


def test_admin_can_list_and_revoke_user_keys(admin_client, authenticated_user, approved_user, created_api_key):
    path = f'/admin/users/{approved_user["user_id"]}/api-keys'
    assert authenticated_user.get(path).status_code == 403
    response = admin_client.get(path)
    assert response.status_code == 200 and response.headers["Cache-Control"] == "private, no-store"
    key, = response.json()["keys"]
    assert key["id"] == created_api_key["id"]
    assert "api_key" not in key
    revoke = f'/admin/api-keys/{key["id"]}'
    assert authenticated_user.delete(revoke).status_code == 403
    assert admin_client.delete(revoke).json()["is_active"] is False
    assert authenticated_user.get("/models", headers={
        "Authorization": f'Bearer {created_api_key["api_key"]}',
    }).status_code == 401
    audit = admin_client.get("/admin/audit", params={"target_user_id": approved_user["user_id"]}).json()
    assert audit["items"][0]["action"] == "api_key.revoked"


def test_history_cleanup_only_deletes_finalized_old_usage(
    admin_client, authenticated_user, approved_user, integration_db,
):
    user_id = UUID(approved_user["user_id"])
    start = datetime(2001, 2, 1, tzinfo=timezone.utc)
    end = start + timedelta(hours=1)
    old, running, unresolved, boundary, current = [uuid4() for _ in range(5)]
    for request_id, started_at, status in (
        (old, start, RequestStatus.SUCCESS),
        (running, start, RequestStatus.RUNNING),
        (unresolved, start, RequestStatus.FAILED),
        (boundary, end, RequestStatus.SUCCESS),
        (current, datetime.now(timezone.utc), RequestStatus.SUCCESS),
    ):
        integration_db.add(UsageEvent(
            request_id=request_id, user_id=user_id, started_at=started_at, status=status,
            provider="local", model=MODEL,
        ))
    integration_db.add(InferenceAttempt(id=unresolved, user_id=user_id, started_at=start, provider="local"))
    integration_db.commit()
    path = "/admin/usage/history-cleanup"
    window = {"start": start.isoformat(), "before": end.isoformat()}
    try:
        assert authenticated_user.post(path + "/preview", json=window).status_code == 403
        assert authenticated_user.post(path, json=window).status_code == 403
        assert admin_client.post(path, json={**window, "before": datetime.now(timezone.utc).isoformat()}).status_code == 422
        assert admin_client.post(path + "/preview", json=window).json() == {"eligible": 1}
        assert integration_db.get(UsageEvent, old) is not None
        integration_db.rollback()
        assert admin_client.post(path, json=window).json() == {"deleted": 1}
        assert admin_client.post(path, json=window).json() == {"deleted": 0}
        assert integration_db.get(UsageEvent, old) is None
        assert all(integration_db.get(UsageEvent, key) is not None
                   for key in (running, unresolved, boundary, current))
        logs = admin_client.get("/admin/audit", params={"limit": 10}).json()["items"]
        assert any(row["action"] == "usage.history_deleted" and row["new_values"]["deleted"] == 1 for row in logs)
    finally:
        integration_db.rollback()
        for model, ids in ((InferenceAttempt, [unresolved]), (UsageEvent, [running, unresolved, boundary, current, old])):
            for key in ids:
                row = integration_db.get(model, key)
                if row is not None:
                    integration_db.delete(row)
        integration_db.commit()
