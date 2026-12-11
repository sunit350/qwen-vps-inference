import os
from datetime import datetime, timezone
from uuid import uuid4

import pytest

from sqlalchemy.engine import make_url
from fastapi.testclient import TestClient


TEST_PASSWORD = "IntegrationTestPassword123!"


@pytest.fixture
def integration_db(monkeypatch):
    database_url = os.environ.get("DATABASE_URL")

    if not database_url:
        pytest.fail("DATABASE_URL is not configured")

    if make_url(database_url).database != "llm_platform_test":
        pytest.fail(
            "Integration tests must use llm_platform_test"
        )

    from database.connection import SessionLocal
    from gateway.security import login_throttle

    # TestClient sessions share a synthetic peer across independent test accounts.
    monkeypatch.setattr(login_throttle, "LOGIN_SOURCE_LIMIT", 10_000)

    with SessionLocal() as db:
        yield db


@pytest.fixture
def client(integration_db):
    from gateway.main import app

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

    from database.models import (
        User,
        UserRole,
        UserStatus,
        UserLimit,
    )

    from gateway.main import app
    from gateway.security.passwords import hash_password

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


@pytest.fixture
def authenticated_user(client, approved_user):

    response = client.post(
        "/auth/login",
        json={
            "email": approved_user["email"],
            "password": TEST_PASSWORD,
        },
    )

    assert response.status_code == 200

    return client


@pytest.fixture
def created_api_key(authenticated_user):

    response = authenticated_user.post(
        "/auth/api-keys",
        json={
            "name": "Integration Test Key",
            "expires_in_days": 30,
        },
    )

    assert response.status_code == 201

    return response.json()
