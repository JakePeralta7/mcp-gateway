"""E2E: Admin authentication lifecycle."""

from __future__ import annotations

import json

import httpx
from fastapi.testclient import TestClient

from tests.e2e.conftest import (
    ADMIN_PASS,
    ADMIN_USER,
    bootstrap_and_login,
    seed_setup_token,
)


def _bootstrap(client: TestClient) -> None:
    resp = client.post(
        "/api/admin/bootstrap",
        json={
            "username": ADMIN_USER,
            "password": ADMIN_PASS,
            "setup_token": seed_setup_token(),
        },
    )
    assert resp.status_code == 201, resp.text


def test_login_wrong_password(client: TestClient) -> None:
    _bootstrap(client)
    resp = client.post(
        "/api/auth/login",
        json={"login": ADMIN_USER, "password": "wrong"},
    )
    assert resp.status_code == 401


def test_me_without_session_returns_401(client: TestClient) -> None:
    _bootstrap(client)
    # Bootstrap issues a session so the wizard can immediately save config.
    # Clear it to exercise the anonymous path.
    client.cookies.clear()
    resp = client.get("/api/me")
    assert resp.status_code == 401


def test_logout_invalidates_session(client: TestClient) -> None:
    bootstrap_and_login(client)
    resp = client.get("/api/me")
    assert resp.status_code == 200
    assert resp.json()["username"] == ADMIN_USER

    resp = client.post("/api/auth/logout")
    assert resp.status_code == 204

    resp = client.get("/api/me")
    assert resp.status_code == 401


def test_healthz_is_public(client: TestClient) -> None:
    resp = client.get("/healthz")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_readyz_is_public_and_ready_when_db_and_manager_up(client: TestClient) -> None:
    resp = client.get("/readyz")
    assert resp.status_code == 200
    assert resp.json() == {
        "status": "ready",
        "checks": {"database": "ok", "manager": "ok", "audit": "ok"},
    }
    assert resp.headers["cache-control"] == "no-store"


def test_readyz_503_when_manager_not_started(client: TestClient, app, monkeypatch) -> None:
    monkeypatch.setattr(app.state.manager, "_started", False)
    resp = client.get("/readyz")
    assert resp.status_code == 503
    assert resp.json() == {
        "status": "not_ready",
        "reason": "manager_not_started",
        "checks": {"database": "ok", "manager": "unavailable", "audit": "ok"},
    }
    assert resp.headers["cache-control"] == "no-store"
    # Liveness is unaffected: /healthz stays 200 so the process is not restarted.
    assert client.get("/healthz").status_code == 200


def test_admin_routes_require_session(client: TestClient) -> None:
    for path in [
        "/api/admin/workspaces",
        "/api/admin/mcps?workspace_id=1",
        "/api/admin/agents?workspace_id=1",
        "/api/admin/policies?workspace_id=1",
    ]:
        resp = client.get(path)
        assert resp.status_code == 401, f"{path} should require auth"


def test_oidc_rejects_discovery_with_mismatched_issuer(client: TestClient, monkeypatch) -> None:
    from mcp_gateway.config import settings

    monkeypatch.setattr(settings, "oidc_issuer_url", "https://issuer.test")
    monkeypatch.setattr(settings, "oidc_client_id", "gateway-client")
    # T71: authorize refuses to start with an unconfigured groups gate, so
    # configure one to reach the discovery check this test exercises.
    monkeypatch.setattr(settings, "oidc_allowed_groups", ["operators"])

    async def _mismatched_discovery(self, url: str, *args, **kwargs) -> httpx.Response:
        assert url == "https://issuer.test/.well-known/openid-configuration"
        return httpx.Response(
            200,
            request=httpx.Request("GET", url),
            json={
                "issuer": "https://evil.test",
                "authorization_endpoint": "https://evil.test/authorize",
                "token_endpoint": "https://evil.test/token",
                "jwks_uri": "https://evil.test/jwks",
            },
        )

    monkeypatch.setattr(httpx.AsyncClient, "get", _mismatched_discovery)

    authorize = client.get("/api/auth/oidc/authorize", follow_redirects=False)
    assert authorize.status_code == 502, authorize.text
    assert "evil.test" not in authorize.headers.get("Location", "")

    client.cookies.set(
        "oidc_state",
        json.dumps({"verifier": "verifier", "state": "state", "nonce": "nonce"}),
    )
    callback = client.get(
        "/api/auth/oidc/callback",
        params={"code": "code", "state": "state"},
        follow_redirects=False,
    )
    assert callback.status_code == 502, callback.text
