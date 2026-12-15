"""E2E: OIDC user login/logout events reach the audit log."""

from __future__ import annotations

import json

from fastapi.testclient import TestClient

from tests.e2e.conftest import bootstrap_and_login

_USERNAME = "audit-user"


class _FakeJWTValidator:
    def __init__(self, **kwargs) -> None:
        return None

    async def validate(self, token: str) -> dict[str, str]:
        return {
            "sub": "audit-user-sub",
            "preferred_username": _USERNAME,
            "name": "Audit User",
            "email": "audit-user@example.test",
            "nonce": "expected-nonce",
            # T71 gate: the fake issuer user is a member of the configured
            # allowed group, so the (unchanged) success path still applies.
            "groups": ["operators"],
        }

    async def close(self) -> None:
        return None


def _mock_oidc(monkeypatch) -> None:
    from mcp_gateway.auth import oidc_auth
    from mcp_gateway.config import settings

    monkeypatch.setattr(settings, "oidc_issuer_url", "https://issuer.test")
    monkeypatch.setattr(settings, "oidc_client_id", "gateway-client")
    monkeypatch.setattr(settings, "oidc_allowed_groups", ["operators"])

    async def discovery(issuer: str, ssl_verify: bool = True) -> dict:
        return {
            "authorization_endpoint": "https://issuer.test/authorize",
            "token_endpoint": "https://issuer.test/token",
            "userinfo_endpoint": "https://issuer.test/userinfo",
            "jwks_uri": "https://issuer.test/jwks",
        }

    async def exchange(code, verifier, discovery, **kwargs) -> dict:
        return {"access_token": "access-token", "id_token": "id-token"}

    async def userinfo(endpoint, access_token, **kwargs) -> dict:
        return {"sub": "audit-user-sub", "preferred_username": _USERNAME}

    monkeypatch.setattr(oidc_auth, "_fetch_discovery", discovery)
    monkeypatch.setattr(oidc_auth, "_exchange_code", exchange)
    monkeypatch.setattr(oidc_auth, "_fetch_userinfo", userinfo)
    monkeypatch.setattr(oidc_auth, "JWTValidator", _FakeJWTValidator)


def test_user_login_and_logout_are_audited(client: TestClient, monkeypatch) -> None:
    _mock_oidc(monkeypatch)
    client.cookies.set(
        "oidc_state",
        json.dumps({"verifier": "verifier", "state": "expected-state", "nonce": "expected-nonce"}),
    )

    callback = client.get(
        "/api/auth/oidc/callback",
        params={"code": "code", "state": "expected-state"},
        follow_redirects=False,
    )
    assert callback.status_code == 302, callback.text

    me = client.get("/api/me")
    assert me.status_code == 200
    user_id = me.json()["id"]
    assert me.json()["username"] == _USERNAME

    logout = client.post("/api/auth/logout")
    assert logout.status_code == 204
    assert client.get("/api/me").status_code == 401  # user session was revoked

    bootstrap_and_login(client)
    login_rows = client.get(
        "/api/admin/audit", params={"operation": "user_login", "limit": 50}
    ).json()["items"]
    login = next((row for row in login_rows if row["actor_name"] == _USERNAME), None)
    assert login is not None
    assert login["actor_type"] == "user"
    assert login["actor_id"] == str(user_id)
    assert login["dataset"] == "authentication"
    assert login["action"] == "login"
    assert login["object_name"] == _USERNAME

    logout_rows = client.get(
        "/api/admin/audit", params={"operation": "user_logout", "limit": 50}
    ).json()["items"]
    logout_row = next((row for row in logout_rows if row["actor_name"] == _USERNAME), None)
    assert logout_row is not None
    assert logout_row["actor_type"] == "user"
    assert logout_row["action"] == "logout"
