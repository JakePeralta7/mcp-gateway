"""E2E: Admin authentication lifecycle."""

from __future__ import annotations

from fastapi.testclient import TestClient

from tests.e2e.conftest import ADMIN_PASS, ADMIN_USER, bootstrap_and_login


def test_bootstrap_creates_first_admin(client: TestClient) -> None:
    resp = client.get("/api/admin/bootstrap-status")
    assert resp.status_code == 200
    assert resp.json()["needs_bootstrap"] is True

    resp = client.post(
        "/api/admin/bootstrap",
        json={"username": ADMIN_USER, "password": ADMIN_PASS},
    )
    assert resp.status_code == 201
    data = resp.json()
    assert data["username"] == ADMIN_USER


def test_second_bootstrap_returns_409(client: TestClient) -> None:
    bootstrap_and_login(client)
    resp = client.post(
        "/api/admin/bootstrap",
        json={"username": "other", "password": "password123"},
    )
    assert resp.status_code == 409


def test_login_correct_credentials(client: TestClient) -> None:
    bootstrap_and_login(client)
    resp = client.get("/api/me")
    assert resp.status_code == 200
    assert resp.json()["username"] == ADMIN_USER


def test_login_wrong_password(client: TestClient) -> None:
    client.post(
        "/api/admin/bootstrap",
        json={"username": ADMIN_USER, "password": ADMIN_PASS},
    )
    resp = client.post(
        "/api/auth/login",
        json={"login": ADMIN_USER, "password": "wrong"},
    )
    assert resp.status_code == 401


def test_me_without_session_returns_401(client: TestClient) -> None:
    client.post(
        "/api/admin/bootstrap",
        json={"username": ADMIN_USER, "password": ADMIN_PASS},
    )
    resp = client.get("/api/me")
    assert resp.status_code == 401


def test_logout_invalidates_session(client: TestClient) -> None:
    bootstrap_and_login(client)
    resp = client.post("/api/auth/logout")
    assert resp.status_code == 204

    resp = client.get("/api/me")
    assert resp.status_code == 401


def test_healthz_is_public(client: TestClient) -> None:
    resp = client.get("/healthz")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_admin_routes_require_session(client: TestClient) -> None:
    for path in [
        "/api/admin/workspaces",
        "/api/admin/mcps?workspace_id=1",
        "/api/admin/agents?workspace_id=1",
        "/api/admin/policies?workspace_id=1",
    ]:
        resp = client.get(path)
        assert resp.status_code == 401, f"{path} should require auth"
