"""Additive /api/v1 prefix: same handler and response as /api.

Service-free: a Starlette app behind the pure-ASGI alias middleware.
"""

from __future__ import annotations

from fastapi.testclient import TestClient
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from mcp_gateway.middleware.api_version import ApiVersionMiddleware, versioned_path


async def _ping(request):
    return JSONResponse({"path": request.url.path, "ok": True})


def _client() -> TestClient:
    app = Starlette(routes=[Route("/api/ping", _ping)])
    return TestClient(ApiVersionMiddleware(app))


def test_versioned_path_mapping() -> None:
    assert versioned_path("/api/v1/ping") == "/api/ping"
    assert versioned_path("/api/v1") == "/api"
    assert versioned_path("/api/ping") is None
    assert versioned_path("/mcp/v1/guid") is None
    assert versioned_path("/oauth/v1/token") is None


def test_api_v1_reaches_the_same_handler() -> None:
    client = _client()
    legacy = client.get("/api/ping")
    versioned = client.get("/api/v1/ping")
    assert legacy.status_code == versioned.status_code == 200
    assert legacy.json() == {"path": "/api/ping", "ok": True}
    assert versioned.json() == legacy.json()


def test_unknown_paths_404_under_both_prefixes() -> None:
    client = _client()
    assert client.get("/api/missing").status_code == 404
    assert client.get("/api/v1/missing").status_code == 404
