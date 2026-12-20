"""H3: /api/v1 and /api share one authentication rate-limit budget.

Service-free: the Postgres fixed-window counter is replaced with an
in-memory fake, and the real ApiVersionMiddleware rewrite is in the stack.
"""

from __future__ import annotations

from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

import mcp_gateway.security.middleware as security_middleware
from mcp_gateway.middleware.api_version import ApiVersionMiddleware, versioned_path
from mcp_gateway.middleware.registry import RATE_LIMIT_RULES, REQUIRED_RATE_LIMIT_ENDPOINTS
from mcp_gateway.security.middleware import RateLimitMiddleware


def _client() -> TestClient:
    app = FastAPI()

    @app.post("/api/auth/login")
    async def login() -> dict[str, bool]:
        return {"ok": True}

    # Added inner first: Starlette prepends, so the limiter wraps the rewrite
    # exactly like the production registry (rate_limit is outermost).
    app.add_middleware(ApiVersionMiddleware)
    app.add_middleware(
        RateLimitMiddleware,
        db_factory=object(),
        requests_per_window=5,
        window_seconds=60,
        endpoints=["/api/auth/login"],
    )
    return TestClient(app, raise_server_exceptions=False)


def test_login_budget_is_shared_between_prefixes(monkeypatch) -> None:
    calls: list[str] = []

    async def fake_increment(factory, *, scope, key, limit, window_seconds):
        assert limit == 5
        assert window_seconds == 60
        calls.append(scope)
        return SimpleNamespace(
            allowed=calls.count(scope) <= limit,
            retry_after_seconds=7,
        )

    monkeypatch.setattr(security_middleware, "increment_fixed_window", fake_increment)
    client = _client()

    for _ in range(5):
        assert client.post("/api/auth/login").status_code == 200
    blocked = client.post("/api/v1/auth/login")
    assert blocked.status_code == 429
    assert blocked.headers["retry-after"] == "7"
    assert blocked.json()["code"] == "rate_limit_exceeded"
    # One counter scope: the alias never gets a second budget.
    assert calls == ["/api/auth/login"] * 6


def test_versioned_alias_normalizes_to_the_policied_endpoint() -> None:
    policied = {rule.path for rule in RATE_LIMIT_RULES}
    for endpoint in REQUIRED_RATE_LIMIT_ENDPOINTS:
        assert endpoint in policied
        if endpoint.startswith("/api/"):
            alias = "/api/v1" + endpoint.removeprefix("/api")
            assert versioned_path(alias) == endpoint


def test_rate_limit_is_outside_the_api_version_rewrite() -> None:
    from mcp_gateway.middleware.registry import middleware_specs

    orders = {spec.name: spec.order for spec in middleware_specs()}
    # Lower order is added later and wraps the stack (Starlette prepends).
    assert orders["rate_limit"] < orders["api_version"]
