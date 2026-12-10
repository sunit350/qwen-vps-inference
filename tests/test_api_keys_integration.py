from datetime import datetime, timezone, timedelta
from uuid import UUID, uuid4

from fastapi.testclient import TestClient

from database.models import APIKey
from gateway.main import app


def test_create_api_key(created_api_key):

    assert created_api_key["id"]
    assert created_api_key["api_key"].startswith("llm_")
    assert created_api_key["is_active"] is True
    assert "key_hash" not in created_api_key


def test_api_key_authentication(created_api_key):

    with TestClient(app) as client:

        response = client.get(
            "/models",
            headers={
                "Authorization":
                    f"Bearer {created_api_key['api_key']}",
            },
        )

        assert response.status_code == 200
        assert len(
            response.json()["available_tasks"]
        ) == 5


def test_list_api_keys(
    authenticated_user,
    created_api_key,
):

    response = authenticated_user.get(
        "/auth/api-keys"
    )

    assert response.status_code == 200

    keys = response.json()["keys"]

    assert any(
        key["id"] == created_api_key["id"]
        for key in keys
    )


def test_api_key_secrets_not_exposed(
    authenticated_user,
    created_api_key,
):

    response = authenticated_user.get(
        "/auth/api-keys"
    )

    assert response.status_code == 200

    for key in response.json()["keys"]:
        assert "api_key" not in key
        assert "key_hash" not in key

    assert created_api_key["api_key"] not in response.text


def test_revoke_own_api_key(
    authenticated_user,
    created_api_key,
):

    key_id = created_api_key["id"]

    response = authenticated_user.delete(
        f"/auth/api-keys/{key_id}"
    )

    assert response.status_code == 200
    assert response.json()["is_active"] is False
    assert response.json()["revoked_at"] is not None


def test_revoked_key_cannot_authenticate(
    authenticated_user,
    created_api_key,
):

    key_id = created_api_key["id"]

    response = authenticated_user.delete(
        f"/auth/api-keys/{key_id}"
    )

    assert response.status_code == 200

    with TestClient(app) as client:

        response = client.get(
            "/models",
            headers={
                "Authorization":
                    f"Bearer {created_api_key['api_key']}",
            },
        )

        assert response.status_code == 401


def test_cannot_revoke_another_users_key(
    created_api_key,
    admin_client,
):

    email = f"other-{uuid4().hex}@example.com"
    password = "IntegrationTestPassword123!"

    with TestClient(app) as other_client:

        registration = other_client.post(
            "/auth/register",
            json={
                "email": email,
                "full_name": "Another Test User",
                "password": password,
            },
        )

        assert registration.status_code == 201

        user_id = registration.json()["user_id"]

        approval = admin_client.post(
            f"/admin/users/{user_id}/approve",
            json={
                "reason": "Integration test",
            },
        )

        assert approval.status_code == 200

        login = other_client.post(
            "/auth/login",
            json={
                "email": email,
                "password": password,
            },
        )

        assert login.status_code == 200

        key_id = created_api_key["id"]

        response = other_client.delete(
            f"/auth/api-keys/{key_id}"
        )

        assert response.status_code == 404

    with TestClient(app) as owner_key_client:

        response = owner_key_client.get(
            "/models",
            headers={
                "Authorization":
                    f"Bearer {created_api_key['api_key']}",
            },
        )

        assert response.status_code == 200


def test_admin_can_revoke_api_key(
    admin_client,
    created_api_key,
):

    key_id = created_api_key["id"]

    response = admin_client.delete(
        f"/admin/api-keys/{key_id}"
    )

    assert response.status_code == 200

    with TestClient(app) as client:

        response = client.get(
            "/models",
            headers={
                "Authorization":
                    f"Bearer {created_api_key['api_key']}",
            },
        )

        assert response.status_code == 401


def test_maximum_active_api_keys(
    authenticated_user,
):

    for index in range(5):

        response = authenticated_user.post(
            "/auth/api-keys",
            json={
                "name": f"Test Key {index}",
                "expires_in_days": 30,
            },
        )

        assert response.status_code == 201

    response = authenticated_user.post(
        "/auth/api-keys",
        json={
            "name": "Sixth Test Key",
            "expires_in_days": 30,
        },
    )

    assert response.status_code == 409


def test_expired_api_key(
    integration_db,
    created_api_key,
):

    key = integration_db.get(
        APIKey,
        UUID(created_api_key["id"]),
    )

    assert key is not None

    key.expires_at = (
        datetime.now(timezone.utc)
        - timedelta(days=1)
    )

    integration_db.commit()

    with TestClient(app) as client:

        response = client.get(
            "/models",
            headers={
                "Authorization":
                    f"Bearer {created_api_key['api_key']}",
            },
        )

        assert response.status_code == 401