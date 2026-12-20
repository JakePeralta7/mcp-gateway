"""Middleware order, rate-limit policy, and observability exclusions.

Security-sensitive policy lives here as named facts. Implementations stay in
their middleware modules; the app factory only applies this registry.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from importlib import import_module
from typing import TYPE_CHECKING, Any, cast

from mcp_gateway.auth.runtime import AuthRuntime

if TYPE_CHECKING:
    from fastapi import FastAPI
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


@dataclass(frozen=True)
class MiddlewareSpec:
    """One ASGI middleware and its execution priority (lower wraps higher).

    Starlette's ``add_middleware`` prepends, so a lower ``order`` is added
    later and ends up *outermost*: requests enter in ascending order and the
    highest order runs closest to the router.

    ``target`` names the ASGI app the middleware wraps: ``"app"`` for the
    gateway FastAPI app, ``"mcp"`` for the agent-facing MCP sub-app.
    """

    name: str
    class_path: str
    order: int
    stream_safe: bool
    target: str = "app"


@dataclass(frozen=True)
class RateLimitRule:
    """A single authentication endpoint's request budget."""

    path: str
    requests_per_window: int
    window_seconds: int


# Execution order: lower priority wraps higher priority (Starlette's
# ``add_middleware`` prepends, so the registry applies specs in descending
# order and the lowest order is outermost at request time).
MIDDLEWARE_SPECS: tuple[MiddlewareSpec, ...] = (
    # Innermost (added first, so it runs closest to the router): resolves
    # forwarded headers before routing. Outer middleware parse the trusted
    # headers themselves (ADR 0019; uvicorn's proxy layer is disabled).
    MiddlewareSpec(
        "proxy_headers",
        "mcp_gateway.security.proxy_headers.ProxyHeadersMiddleware",
        700,
        stream_safe=True,
    ),
    MiddlewareSpec(
        "metrics", "mcp_gateway.middleware.metrics.MetricsMiddleware", 600, stream_safe=True
    ),
    MiddlewareSpec("trace", "mcp_gateway.middleware.trace_id.TraceIDMiddleware", 500, True),
    MiddlewareSpec(
        "audit_context",
        "mcp_gateway.middleware.audit_context.AuditContextMiddleware",
        400,
        stream_safe=True,
    ),
    MiddlewareSpec(
        "api_version",
        "mcp_gateway.middleware.api_version.ApiVersionMiddleware",
        550,
        True,
    ),
    MiddlewareSpec("csrf", "mcp_gateway.middleware.csrf.CsrfMiddleware", 350, True),
    MiddlewareSpec(
        "transport_security",
        "mcp_gateway.security.transport_security.TransportSecurityMiddleware",
        300,
        stream_safe=False,
    ),
    MiddlewareSpec(
        "request_size",
        "mcp_gateway.security.middleware.RequestSizeLimitMiddleware",
        200,
        stream_safe=True,
    ),
    MiddlewareSpec("rate_limit", "mcp_gateway.security.middleware.RateLimitMiddleware", 100, False),
    # Outermost: stamps token-authenticated responses once auth has run.
    MiddlewareSpec(
        "no_store", "mcp_gateway.middleware.no_store.NoStoreMiddleware", 90, stream_safe=True
    ),
    # Agent auth wraps the MCP sub-app, not the gateway app; its order only
    # needs to be unique within the registry.
    MiddlewareSpec(
        "agent_auth",
        "mcp_gateway.proxy.http_transport.AgentAuthMiddleware",
        50,
        stream_safe=False,
        target="mcp",
    ),
)

REQUIRED_RATE_LIMIT_ENDPOINTS: frozenset[str] = frozenset(
    {"/api/auth/login", "/api/admin/bootstrap", "/oauth/register", "/oauth/token"}
)

RATE_LIMIT_RULES: tuple[RateLimitRule, ...] = tuple(
    RateLimitRule(path, 5, 60) for path in sorted(REQUIRED_RATE_LIMIT_ENDPOINTS)
)

#: Paths that must never feed the HTTP latency dashboard.
METRICS_SKIP_PREFIXES: tuple[str, ...] = ("/metrics", "/assets/", "/favicon", "/static/")


def middleware_specs(target: str = "app") -> tuple[MiddlewareSpec, ...]:
    """Middleware for ``target`` in Starlette ``add_middleware`` order."""
    return tuple(
        sorted(
            (spec for spec in MIDDLEWARE_SPECS if spec.target == target),
            key=lambda spec: spec.order,
            reverse=True,
        )
    )


def rate_limit_configs() -> list[dict[str, object]]:
    """Group rate-limit rules into constructor arguments."""
    grouped: dict[tuple[int, int], list[str]] = {}
    for rule in RATE_LIMIT_RULES:
        grouped.setdefault((rule.requests_per_window, rule.window_seconds), []).append(rule.path)
    return [
        {
            "requests_per_window": limit,
            "window_seconds": window,
            "endpoints": paths,
        }
        for (limit, window), paths in grouped.items()
    ]


def validate_rate_limit_policy() -> None:
    """Fail boot if an auth/bootstrap endpoint lost its policy."""
    covered = {rule.path for rule in RATE_LIMIT_RULES}
    if missing := sorted(REQUIRED_RATE_LIMIT_ENDPOINTS - covered):
        raise RuntimeError(f"rate-limit policy missing for: {', '.join(missing)}")


def resolve_middleware_class(class_path: str) -> type[Any]:
    module_name, _, attr = class_path.rpartition(".")
    return getattr(import_module(module_name), attr)


def apply_middlewares(
    app: FastAPI,
    *,
    max_request_size_bytes: int,
    auth_runtime: AuthRuntime,
    auth_runtime_provider: Callable[[], AuthRuntime],
    db_factory: async_sessionmaker[AsyncSession] | None = None,
) -> None:
    """Add every registered middleware in Starlette's reversed wrap order.

    ``auth_runtime`` is the composition root's explicit auth/security policy
    snapshot for construction-bound middleware; ``auth_runtime_provider``
    resolves it per request for the CSRF middleware (the app lifespan may load
    the DB config after construction). Middlewares receive values as
    constructor arguments instead of reading the process settings singleton.
    """
    validate_rate_limit_policy()
    kwargs_by_name: dict[str, dict[str, Any]] = {
        "request_size": {"max_size_bytes": max_request_size_bytes},
        "csrf": {"runtime_provider": auth_runtime_provider, "db_factory": db_factory},
        "transport_security": {
            "allowed_origins": list(auth_runtime.allowed_origins),
            "allowed_hosts": list(auth_runtime.allowed_hosts),
        },
        "audit_context": {"trusted_proxies": auth_runtime.trusted_proxies},
        "proxy_headers": {"trusted_proxies": auth_runtime.trusted_proxies},
    }
    for spec in middleware_specs():
        middleware_class = resolve_middleware_class(spec.class_path)
        if spec.name == "rate_limit":
            for config in rate_limit_configs():
                app.add_middleware(
                    cast(Any, middleware_class),
                    db_factory=db_factory,
                    trusted_proxies=auth_runtime.trusted_proxies,
                    **config,
                )
            continue
        app.add_middleware(cast(Any, middleware_class), **kwargs_by_name.get(spec.name, {}))


def apply_agent_auth(app: Any, **kwargs: Any) -> None:
    """Add the registered MCP-sub-app middleware (agent authentication)."""
    for spec in middleware_specs(target="mcp"):
        middleware_class = resolve_middleware_class(spec.class_path)
        app.add_middleware(cast(Any, middleware_class), **kwargs)
