"""Cache-Control: no-store on token-authenticated responses (hub ADR 0022).

Service-free: the middleware reads request state that the auth dependency
sets after a bearer token is validated and authorized.
"""

from __future__ import annotations

from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

from mcp_gateway.middleware.no_store import NoStoreMiddleware


def _client(token_authenticated: bool) -> TestClient:
    app = FastAPI()

    @app.get("/api/thing")
    async def thing(request: Request) -> dict[str, bool]:
        if token_authenticated:
            request.state.auth_method = "token"
        return {"ok": True}

    @app.get("/api/fail")
    async def fail(request: Request) -> dict[str, bool]:
        if token_authenticated:
            request.state.auth_method = "token"
        raise HTTPException(status_code=403, detail="scope_forbidden")

    app.add_middleware(NoStoreMiddleware)
    return TestClient(app, raise_server_exceptions=False)


def test_token_authenticated_success_is_no_store() -> None:
    response = _client(token_authenticated=True).get("/api/thing")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"


def test_token_authenticated_error_is_no_store() -> None:
    response = _client(token_authenticated=True).get("/api/fail")
    assert response.status_code == 403
    assert response.headers["cache-control"] == "no-store"


def test_session_authenticated_response_is_unchanged() -> None:
    response = _client(token_authenticated=False).get("/api/thing")
    assert response.status_code == 200
    assert "cache-control" not in response.headers
