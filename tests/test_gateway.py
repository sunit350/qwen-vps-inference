from uuid import uuid4

import pytest

from fastapi.testclient import TestClient

from gateway.main import app

from gateway.auth.inference_auth import (
    AuthContext,
    get_inference_auth,
)


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def authenticated_client(client):

    def override_auth():
        return AuthContext(
            user_id=uuid4(),
            api_key_id=None,
            auth_method="session",
        )

    app.dependency_overrides[get_inference_auth] = override_auth

    try:
        yield client
    finally:
        app.dependency_overrides.pop(
            get_inference_auth,
            None,
        )


def test_health(client):
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_models_requires_authentication(client):
    response = client.get("/models")

    assert response.status_code == 401


def test_models(authenticated_client):
    response = authenticated_client.get("/models")

    assert response.status_code == 200
    assert len(response.json()["available_tasks"]) == 5


def test_invalid_task(authenticated_client):
    response = authenticated_client.post(
        "/chat",
        json={
            "task_type": "unknown",
            "message": "Hello",
        },
    )

    assert response.status_code == 400


def test_empty_message(authenticated_client):
    response = authenticated_client.post(
        "/chat",
        json={
            "task_type": "general",
            "message": "",
        },
    )

    assert response.status_code == 422


def test_chat_requires_authentication(client):
    response = client.post(
        "/chat",
        json={
            "task_type": "general",
            "message": "Hello",
        },
    )

    assert response.status_code == 401


def test_inference_requires_authentication(client):
    response = client.post(
        "/v1/inference",
        json={
            "provider": "local",
            "model": "qwen3-0.6b-q4_k_m",
            "prompt": "Hello",
        },
    )

    assert response.status_code == 401


def test_unsupported_model(authenticated_client):
    response = authenticated_client.post(
        "/v1/inference",
        json={
            "provider": "local",
            "model": "unknown-model",
            "prompt": "Hello",
        },
    )

    assert response.status_code == 400


def test_invalid_api_key(client):
    response = client.get(
        "/models",
        headers={
            "Authorization": "Bearer invalid-key",
        },
    )

    assert response.status_code == 401