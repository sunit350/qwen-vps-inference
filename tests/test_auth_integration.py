from datetime import datetime, timezone
from uuid import uuid4

import pytest

from fastapi.testclient import TestClient

from database.models import (
    User,
    UserRole,
    UserStatus,
    UserLimit,
)

from gateway.main import app
from gateway.security.passwords import hash_password


TEST_PASSWORD = "IntegrationTestPassword123!"


@pytest.fixture
def client(integration_db):
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def registered_user(client):

    payload = {
        "email": f"user-{uuid4().hex}@example.com",
        "full_name": "Integration Test User",
        "password": TEST_PASSWORD,
    }

    response = client.post(
        "/auth/register",
        json=payload,
    )

    assert response.status_code == 201

    return {
        **payload,
        "user_id": response.json()["user_id"],
    }


@pytest.fixture
def admin_client(integration_db):

    email = f"admin-{uuid4().hex}@example.com"

    admin = User(
        email=email,
        full_name="Integration Test Admin",
        password_hash=hash_password(TEST_PASSWORD),
        role=UserRole.ADMIN,
        status=UserStatus.ACTIVE,
        approved_at=datetime.now(timezone.utc),
    )

    integration_db.add(admin)
    integration_db.flush()

    integration_db.add(
        UserLimit(user_id=admin.id)
    )

    integration_db.commit()

    with TestClient(app) as client:

        response = client.post(
            "/auth/login",
            json={
                "email": email,
                "password": TEST_PASSWORD,
            },
        )

        assert response.status_code == 200

        yield client


@pytest.fixture
def approved_user(registered_user, admin_client):

    response = admin_client.post(
        f"/admin/users/{registered_user['user_id']}/approve",
        json={
            "reason": "Integration test approval",
        },
    )

    assert response.status_code == 200

    return registered_user


def test_registration(registered_user):

    assert registered_user["user_id"]


def test_duplicate_registration(client, registered_user):

    response = client.post(
        "/auth/register",
        json={
            "email": registered_user["email"],
            "full_name": registered_user["full_name"],
            "password": TEST_PASSWORD,
        },
    )

    assert response.status_code == 409


def test_pending_user_cannot_login(client, registered_user):

    response = client.post(
        "/auth/login",
        json={
            "email": registered_user["email"],
            "password": TEST_PASSWORD,
        },
    )

    assert response.status_code == 403


def test_approved_user_login(client, approved_user):

    response = client.post(
        "/auth/login",
        json={
            "email": approved_user["email"],
            "password": TEST_PASSWORD,
        },
    )

    assert response.status_code == 200
    assert "llm_session" in client.cookies


def test_invalid_password(client, approved_user):

    response = client.post(
        "/auth/login",
        json={
            "email": approved_user["email"],
            "password": "IncorrectPassword123!",
        },
    )

    assert response.status_code == 401


def test_authenticated_profile(client, approved_user):

    login = client.post(
        "/auth/login",
        json={
            "email": approved_user["email"],
            "password": TEST_PASSWORD,
        },
    )

    assert login.status_code == 200

    response = client.get("/auth/me")

    assert response.status_code == 200
    assert response.json()["email"] == approved_user["email"]
    assert response.json()["role"] == "user"


def test_regular_user_cannot_access_admin(
    client,
    approved_user,
):

    login = client.post(
        "/auth/login",
        json={
            "email": approved_user["email"],
            "password": TEST_PASSWORD,
        },
    )

    assert login.status_code == 200

    response = client.get("/admin/users")

    assert response.status_code == 403


def test_admin_can_list_users(admin_client):

    response = admin_client.get("/admin/users")

    assert response.status_code == 200
    assert "users" in response.json()


def test_logout_invalidates_session(client, approved_user):

    login = client.post(
        "/auth/login",
        json={
            "email": approved_user["email"],
            "password": TEST_PASSWORD,
        },
    )

    assert login.status_code == 200

    session_token = client.cookies.get("llm_session")

    response = client.post("/auth/logout")

    assert response.status_code == 200

    response = client.get(
        "/auth/me",
        headers={
            "Cookie": f"llm_session={session_token}",
        },
    )

    assert response.status_code == 401


def test_suspended_user_loses_access(
    client,
    approved_user,
    admin_client,
):

    login = client.post(
        "/auth/login",
        json={
            "email": approved_user["email"],
            "password": TEST_PASSWORD,
        },
    )

    assert login.status_code == 200

    response = admin_client.post(
        f"/admin/users/{approved_user['user_id']}/suspend",
        json={
            "reason": "Integration test suspension",
        },
    )

    assert response.status_code == 200

    response = client.get("/auth/me")

    assert response.status_code in (401, 403)

    response = client.post(
        "/auth/login",
        json={
            "email": approved_user["email"],
            "password": TEST_PASSWORD,
        },
    )

    assert response.status_code == 403