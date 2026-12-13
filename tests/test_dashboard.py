from database.models import RegisteredModel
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
    for asset in ("dashboard.js", "dashboard.css", "ui.js", "workbench.js", "admin.js", "experiments.js"):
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
