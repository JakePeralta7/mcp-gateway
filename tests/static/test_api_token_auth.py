"""Bearer-token auth precedence, scope and CSRF-waiver matrix.

Service-free: the auth dependency's DB lookup and the CSRF middleware's
bearer validation are replaced with fakes; real Postgres coverage lives in
tests/e2e/test_api_tokens.py.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from starlette.requests import Request

from mcp_gateway.auth.api_tokens import TokenPrincipal
from mcp_gateway.auth.csrf import mint_for_session
from mcp_gateway.auth.dependencies import _resolve_bearer
from mcp_gateway.auth.runtime import AuthRuntime
from mcp_gateway.db.models import AdminUser, User
from mcp_gateway.middleware.csrf import CSRF_COOKIE, CsrfMiddleware

_SESSION = "raw-session"


def _request(
    method: str = "GET",
    path: str = "/api/health",
    headers: dict[str, str] | None = None,
    route_template: str | None = None,
) -> Request:
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": [
            (key.lower().encode("latin-1"), value.encode("latin-1"))
            for key, value in (headers or {}).items()
        ],
        "server": ("testserver", 80),
        "client": ("127.0.0.1", 1234),
        "root_path": "",
        "state": {},
    }
    if route_template is not None:
        scope["route"] = SimpleNamespace(path_format=route_template)
    return Request(scope)


def _admin_principal(scopes: tuple[str, ...] = ("read", "write")) -> TokenPrincipal:
    admin = AdminUser(id=1, username="root", password_hash="x")
    return TokenPrincipal(
        token_id=4, name="ci", prefix="mcpapi_abcd1234", scopes=scopes, admin=admin
    )


def _user_principal(scopes: tuple[str, ...] = ("read", "write")) -> TokenPrincipal:
    user = User(id=2, username="alice", oidc_subject="sub", enabled=True)
    return TokenPrincipal(
        token_id=5, name="laptop", prefix="mcpapi_efgh5678", scopes=scopes, user=user
    )


async def test_invalid_bearer_never_falls_back_to_cookie(monkeypatch) -> None:
    async def fake_authenticate(db, plaintext):
        return None

    monkeypatch.setattr("mcp_gateway.auth.dependencies.authenticate_api_token", fake_authenticate)
    request = _request(
        headers={"authorization": "Bearer bogus", "cookie": "mcp_admin_session=raw-session"}
    )
    with pytest.raises(HTTPException) as excinfo:
        await _resolve_bearer(request, db=None)  # type: ignore[arg-type]
    assert excinfo.value.status_code == 401


async def test_non_bearer_authorization_is_rejected(monkeypatch) -> None:
    request = _request(headers={"authorization": "Basic abc"})
    with pytest.raises(HTTPException) as excinfo:
        await _resolve_bearer(request, db=None)  # type: ignore[arg-type]
    assert excinfo.value.status_code == 401


async def test_token_forbidden_family_is_403(monkeypatch) -> None:
    async def fake_authenticate(db, plaintext):
        return _admin_principal()

    monkeypatch.setattr("mcp_gateway.auth.dependencies.authenticate_api_token", fake_authenticate)
    request = _request(
        method="POST", path="/api/auth/tokens", headers={"authorization": "Bearer x"}
    )
    with pytest.raises(HTTPException) as excinfo:
        await _resolve_bearer(request, db=None)  # type: ignore[arg-type]
    assert excinfo.value.status_code == 403
    assert excinfo.value.detail == "scope_forbidden"


async def test_user_token_cannot_reach_admin_routes(monkeypatch) -> None:
    async def fake_authenticate(db, plaintext):
        return _user_principal()

    monkeypatch.setattr("mcp_gateway.auth.dependencies.authenticate_api_token", fake_authenticate)
    request = _request(path="/api/admin/agents", headers={"authorization": "Bearer x"})
    with pytest.raises(HTTPException) as excinfo:
        await _resolve_bearer(request, db=None)  # type: ignore[arg-type]
    assert excinfo.value.status_code == 403
    assert excinfo.value.detail == "scope_forbidden"


async def test_read_scope_blocks_unsafe_operation(monkeypatch) -> None:
    async def fake_authenticate(db, plaintext):
        return _admin_principal(("read",))

    monkeypatch.setattr("mcp_gateway.auth.dependencies.authenticate_api_token", fake_authenticate)
    request = _request(
        method="POST",
        path="/api/admin/policies",
        headers={"authorization": "Bearer x"},
        route_template="/api/admin/policies",
    )
    with pytest.raises(HTTPException) as excinfo:
        await _resolve_bearer(request, db=None)  # type: ignore[arg-type]
    assert excinfo.value.status_code == 403
    assert excinfo.value.detail == "insufficient_scope"


async def test_read_scope_allows_read_only_post_override(monkeypatch) -> None:
    async def fake_authenticate(db, plaintext):
        return _admin_principal(("read",))

    monkeypatch.setattr("mcp_gateway.auth.dependencies.authenticate_api_token", fake_authenticate)
    request = _request(
        method="POST",
        path="/api/admin/mcps/3/test",
        headers={"authorization": "Bearer x"},
        route_template="/api/admin/mcps/{mcp_id}/test",
    )
    resolved = await _resolve_bearer(request, db=None)  # type: ignore[arg-type]
    assert resolved is not None
    assert resolved.is_token
    assert request.state.api_token_id == 4


async def test_write_scope_covers_reads(monkeypatch) -> None:
    async def fake_authenticate(db, plaintext):
        return _admin_principal(("write",))

    monkeypatch.setattr("mcp_gateway.auth.dependencies.authenticate_api_token", fake_authenticate)
    request = _request(
        path="/api/admin/agents",
        headers={"authorization": "Bearer x"},
        route_template="/api/admin/agents",
    )
    resolved = await _resolve_bearer(request, db=None)  # type: ignore[arg-type]
    assert resolved is not None
    assert resolved.token_scopes == ("write",)


def _csrf_client(runtime: AuthRuntime) -> TestClient:
    app = FastAPI()
    app.add_middleware(CsrfMiddleware, runtime_provider=lambda: runtime)

    @app.post("/api/admin/policies")
    async def create_policy() -> dict[str, bool]:
        return {"ok": True}

    @app.post("/api/admin/agents")
    async def create_agent() -> dict[str, bool]:
        return {"ok": True}

    @app.post("/api/auth/tokens")
    async def mint_token() -> dict[str, bool]:
        return {"ok": True}

    @app.post("/api/auth/oidc/token")
    async def oidc_token() -> dict[str, bool]:
        return {"ok": True}

    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture()
def runtime() -> AuthRuntime:
    return AuthRuntime(csrf_secret="unit-test-csrf-secret-not-for-production")


def test_valid_bearer_waives_csrf(monkeypatch, runtime) -> None:
    async def valid(self, plaintext):
        return True

    monkeypatch.setattr(CsrfMiddleware, "_bearer_validates", valid)
    client = _csrf_client(runtime)
    client.cookies.set(runtime.session_cookie_name, _SESSION)
    response = client.post("/api/admin/policies", headers={"authorization": "Bearer x"})
    assert response.status_code == 200


def test_invalid_bearer_does_not_waive_csrf(monkeypatch, runtime) -> None:
    async def invalid(self, plaintext):
        return False

    monkeypatch.setattr(CsrfMiddleware, "_bearer_validates", invalid)
    client = _csrf_client(runtime)
    client.cookies.set(runtime.session_cookie_name, _SESSION)
    client.cookies.set(CSRF_COOKIE, mint_for_session(_SESSION, runtime))
    response = client.post(
        "/api/admin/policies",
        headers={"authorization": "Bearer x", "x-csrf-token": "wrong"},
    )
    assert response.status_code == 403
    assert response.json()["code"] == "csrf_invalid"


def test_valid_bearer_on_token_management_is_403(monkeypatch, runtime) -> None:
    async def valid(self, plaintext):
        return True

    monkeypatch.setattr(CsrfMiddleware, "_bearer_validates", valid)
    client = _csrf_client(runtime)
    response = client.post("/api/auth/tokens", headers={"authorization": "Bearer x"})
    assert response.status_code == 403
    assert response.json()["code"] == "scope_forbidden"


def test_valid_bearer_on_oidc_lifecycle_is_403(monkeypatch, runtime) -> None:
    # The token-forbidden family is refused before CSRF can even be waived;
    # is_csrf_never_exempt_path is the defense-in-depth second rule.
    async def valid(self, plaintext):
        return True

    monkeypatch.setattr(CsrfMiddleware, "_bearer_validates", valid)
    client = _csrf_client(runtime)
    client.cookies.set(runtime.session_cookie_name, _SESSION)
    response = client.post("/api/auth/oidc/token", headers={"authorization": "Bearer x"})
    assert response.status_code == 403
    assert response.json()["code"] == "scope_forbidden"


def test_valid_bearer_on_credential_minting_is_403(monkeypatch, runtime) -> None:
    async def valid(self, plaintext):
        return True

    monkeypatch.setattr(CsrfMiddleware, "_bearer_validates", valid)
    client = _csrf_client(runtime)
    response = client.post("/api/admin/agents", headers={"authorization": "Bearer x"})
    assert response.status_code == 403
    assert response.json()["code"] == "scope_forbidden"


def test_no_session_cookie_passes_through(monkeypatch, runtime) -> None:
    async def invalid(self, plaintext):
        return False

    monkeypatch.setattr(CsrfMiddleware, "_bearer_validates", invalid)
    client = _csrf_client(runtime)
    assert (
        client.post("/api/admin/policies", headers={"authorization": "Bearer x"}).status_code == 200
    )
