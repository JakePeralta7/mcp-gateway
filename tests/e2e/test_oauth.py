"""E2E: PRM endpoint, OIDC agent CRUD echo, callback state, MCP auth middleware."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from tests.e2e.conftest import bootstrap_and_login, create_workspace


class TestProtectedResourceMetadata:
    """RFC 9728 /.well-known/oauth-protected-resource endpoint."""

    def test_prm_returns_404_when_oauth2_disabled(self, client: TestClient) -> None:
        bootstrap_and_login(client)
        resp = client.get("/.well-known/oauth-protected-resource")
        assert resp.status_code == 404


class TestAgentOidcSubject:
    """Admin API agents support auth_type and guid."""

    def test_create_agent_with_oidc_auth_type(self, client: TestClient) -> None:
        bootstrap_and_login(client)
        ws = create_workspace(client, "oidc-ws")
        resp = client.post(
            "/api/admin/agents",
            json={
                "name": "oidc-agent",
                "workspace_id": ws["id"],
                "auth_type": "oidc",
            },
        )
        assert resp.status_code == 201, resp.text
        data = resp.json()
        assert data["auth_type"] == "oidc"
        assert data["guid"] is not None  # GUID auto-generated

    def test_update_agent_auth_type(self, client: TestClient) -> None:
        bootstrap_and_login(client)
        ws = create_workspace(client, "oidc-upd-ws")
        resp = client.post(
            "/api/admin/agents",
            json={
                "name": "oidc-upd-agent",
                "workspace_id": ws["id"],
            },
        )
        assert resp.status_code == 201, resp.text
        agent = resp.json()

        resp = client.put(
            f"/api/admin/agents/{agent['id']}",
            json={
                "name": "oidc-upd-agent",
                "workspace_id": ws["id"],
                "auth_type": "oidc",
            },
        )
        assert resp.status_code == 200
        assert resp.json()["auth_type"] == "oidc"


class TestOIDCCallbackState:
    """The OIDC callback must be bound to the browser that started the flow.

    State/nonce checks happen *before* any code exchange, so these tests
    never reach the network (the issuer is pointed at a closed local port
    only as a belt-and-braces guard).
    """

    @staticmethod
    def _cookie(state: str = "expected-state") -> str:
        return json.dumps(
            {"verifier": "pkce-verifier", "state": state, "nonce": "expected-nonce"}
        )

    def test_missing_code_is_rejected(self, client: TestClient) -> None:
        resp = client.get("/api/auth/oidc/callback", params={"state": "x"})
        assert resp.status_code == 400
        assert resp.json()["detail"] == "Missing authorization code"

    def test_missing_state_cookie_is_rejected(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from mcp_gateway.config import settings

        monkeypatch.setattr(settings, "oidc_issuer_url", "http://127.0.0.1:9")
        resp = client.get(
            "/api/auth/oidc/callback", params={"code": "abc", "state": "x"}
        )
        assert resp.status_code == 400
        assert resp.json()["detail"] == "Missing OIDC state cookie"

    def test_garbage_state_cookie_is_rejected(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from mcp_gateway.config import settings

        monkeypatch.setattr(settings, "oidc_issuer_url", "http://127.0.0.1:9")
        client.cookies.set("oidc_state", "not-json")
        resp = client.get(
            "/api/auth/oidc/callback", params={"code": "abc", "state": "x"}
        )
        assert resp.status_code == 400
        assert resp.json()["detail"] == "Invalid OIDC state cookie"

    def test_state_mismatch_is_rejected(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from mcp_gateway.config import settings

        monkeypatch.setattr(settings, "oidc_issuer_url", "http://127.0.0.1:9")
        client.cookies.set("oidc_state", self._cookie())
        resp = client.get(
            "/api/auth/oidc/callback",
            params={"code": "abc", "state": "attacker-state"},
        )
        assert resp.status_code == 400
        assert resp.json()["detail"] == "Invalid OIDC state parameter"

    def test_matching_state_proceeds_to_token_exchange(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Positive control: a matching state passes the CSRF check and the
        flow continues into validated discovery (unreachable) -> 502."""
        from mcp_gateway.config import settings

        monkeypatch.setattr(settings, "oidc_issuer_url", "http://127.0.0.1:9")
        client.cookies.set("oidc_state", self._cookie())
        resp = client.get(
            "/api/auth/oidc/callback",
            params={"code": "abc", "state": "expected-state"},
        )
        assert resp.status_code == 502
        assert resp.json()["detail"] == "OIDC discovery failed"


class TestMCPAuthMiddleware:
    """Middleware behavior for both auth modes."""

    def test_missing_or_invalid_bearer_token_returns_401(self, client: TestClient) -> None:
        """Missing and invalid tokens both 401; missing carries WWW-Authenticate."""
        bootstrap_and_login(client)
        resp = client.post(
            "/mcp/00000000-0000-0000-0000-000000000000",
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize"},
        )
        assert resp.status_code == 401
        assert "WWW-Authenticate" in resp.headers

        resp = client.post(
            "/mcp/00000000-0000-0000-0000-000000000000",
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize"},
            headers={"Authorization": "Bearer totally-invalid"},
        )
        assert resp.status_code == 401
