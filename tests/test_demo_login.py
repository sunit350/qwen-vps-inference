from uuid import uuid4

from tests.test_inference_integration import MODEL, update_limits


def test_public_demo_uses_admin_managed_account(client, approved_user, admin_client, monkeypatch):
    assert client.get("/auth/demo").json() == {"available": False}
    assert client.post("/auth/demo").status_code == 404

    monkeypatch.setenv("DEMO_ACCOUNT_EMAIL", admin_client.get("/auth/me").json()["email"])
    assert client.post("/auth/demo").status_code == 404

    monkeypatch.setenv("DEMO_ACCOUNT_EMAIL", approved_user["email"])
    update_limits(admin_client, approved_user, allowed_models=[MODEL], daily_request_limit=30)
    assert client.get("/auth/demo").json() == {"available": True}
    assert client.post("/auth/demo", headers={"Origin": "https://other.example"}).status_code == 403
    response = client.post("/auth/demo")
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json()["user"]["user_id"] == approved_user["user_id"]
    assert response.json()["user"]["is_demo"] is True
    assert client.get("/auth/me").json()["role"] == "user"
    assert {model["model_id"] for model in client.get("/models").json()["models"]} == {MODEL}
    assert client.get("/admin/audit").status_code == 403

    # Issued public sessions stay restricted if the demo configuration changes.
    monkeypatch.delenv("DEMO_ACCOUNT_EMAIL")
    assert client.get("/auth/me").json()["is_demo"] is True
    assert client.post("/auth/change-password", json={
        "current_password": approved_user["password"], "new_password": "NewIntegrationPassword123!",
    }).status_code == 403
    assert client.post("/auth/logout-all").status_code == 403
    assert client.get("/auth/api-keys").status_code == 403
    assert client.post("/auth/api-keys", json={"name": "Demo key"}).status_code == 403
    assert client.delete(f"/auth/api-keys/{uuid4()}").status_code == 403

    monkeypatch.setenv("DEMO_ACCOUNT_EMAIL", approved_user["email"])
    assert admin_client.post(f"/admin/users/{approved_user['user_id']}/suspend", json={
        "reason": "End demo",
    }).status_code == 200
    assert client.get("/auth/demo").json() == {"available": False}
    assert client.post("/auth/demo").status_code == 404
    assert client.get("/auth/me").status_code in (401, 403)
