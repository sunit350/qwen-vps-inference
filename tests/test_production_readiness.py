from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from hashlib import sha256
from threading import Barrier
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import func, update

from database.models import LoginAttempt
from gateway import health
from gateway.auth import router as auth_module
from gateway.main import app
from gateway.security import login_throttle
from tests.conftest import TEST_PASSWORD


def test_browser_protection_keeps_cookie_session_safe(authenticated_user, monkeypatch):
    endpoint = "/auth/logout"
    monkeypatch.setenv("PUBLIC_ORIGIN", "https://gateway.example.com")
    for headers in (
        {"Origin": "https://other.example.com", "Sec-Fetch-Site": "same-site"},
        {"Origin": "null"},
        {"Sec-Fetch-Site": "cross-site"},
        {"Content-Type": "application/x-www-form-urlencoded"},
        {"Origin": "http://testserver"},
    ):
        response = authenticated_user.post(endpoint, headers=headers)
        assert response.status_code == 403
        assert authenticated_user.get("/auth/me").status_code == 200
    valid = authenticated_user.post(endpoint, headers={
        "Origin": "https://gateway.example.com", "Sec-Fetch-Site": "same-origin",
    })
    assert valid.status_code == 200
    assert authenticated_user.get("/auth/me").status_code == 401


def test_login_rate_limit_is_atomic_and_expires(integration_db, monkeypatch):
    monkeypatch.setattr(login_throttle, "LOGIN_ACCOUNT_LIMIT", 1)
    target = f"throttle-{uuid4().hex}@example.com"
    barrier = Barrier(2, timeout=5)

    def login(peer):
        with TestClient(app, client=(peer, 50000)) as client:
            barrier.wait()
            return client.post("/auth/login", json={"email": target, "password": TEST_PASSWORD})

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(login, ("198.51.100.41", "198.51.100.42")))
    assert sorted(result.status_code for result in results) == [401, 429]
    limited = next(result for result in results if result.status_code == 429)
    assert 1 <= int(limited.headers["Retry-After"]) <= 300

    integration_db.execute(update(LoginAttempt).where(
        LoginAttempt.account_digest == sha256(target.encode()).hexdigest(),
    ).values(attempted_at=func.clock_timestamp() - timedelta(minutes=6)))
    integration_db.commit()
    with TestClient(app, client=("198.51.100.43", 50000)) as client:
        assert client.post("/auth/login", json={"email": target, "password": TEST_PASSWORD}).status_code == 401


def test_source_limit_blocks_before_password_verification(integration_db, monkeypatch):
    monkeypatch.setattr(login_throttle, "LOGIN_SOURCE_LIMIT", 1)
    def login(client):
        return client.post("/auth/login", json={
            "email": f"throttle-{uuid4().hex}@example.com", "password": TEST_PASSWORD,
        }, headers={"X-Forwarded-For": "203.0.113.1"})

    with TestClient(app, client=(f"peer-{uuid4().hex}", 50000)) as client:
        assert login(client).status_code == 401
        def unexpected(*args):
            raise AssertionError("A blocked login attempted password verification")
        monkeypatch.setattr(auth_module, "verify_password", unexpected)
        assert login(client).status_code == 429


def test_password_rotation_revokes_previous_sessions(authenticated_user, approved_user):
    login = {"email": approved_user["email"], "password": TEST_PASSWORD}
    new_password = f"TestOnly-{uuid4().hex}"
    with TestClient(app) as other, TestClient(app) as former:
        assert other.post("/auth/login", json=login).status_code == 200
        former.cookies.update(authenticated_user.cookies)
        rejected = authenticated_user.post("/auth/change-password", json={
            "current_password": "incorrect", "new_password": new_password,
        })
        assert rejected.status_code == 401 and new_password not in rejected.text
        changed = authenticated_user.post("/auth/change-password", json={
            "current_password": TEST_PASSWORD, "new_password": new_password,
        })
        assert changed.status_code == 200
        assert changed.headers["Cache-Control"] == "no-store"
        assert "HttpOnly" in changed.headers["Set-Cookie"]
        assert authenticated_user.get("/auth/me").status_code == 200
        assert other.get("/auth/me").status_code == 401
        assert former.get("/auth/me").status_code == 401
        assert other.post("/auth/login", json=login).status_code == 401
        assert other.post("/auth/login", json={**login, "password": new_password}).status_code == 200


def test_credential_validation_does_not_echo_passwords(client):
    synthetic = f"test-{uuid4().hex}"
    response = client.post("/auth/login", json={"password": synthetic})
    assert response.status_code == 422
    assert synthetic not in response.text


def test_readiness_waits_for_matching_alembic_revision(client, monkeypatch):
    assert client.get("/health").status_code == 200
    assert client.get("/health/ready").json() == {"status": "ready"}
    monkeypatch.setattr(health, "expected_revisions", lambda: ("different",))
    assert client.get("/health/ready").status_code == 503
    assert client.get("/health").status_code == 200
