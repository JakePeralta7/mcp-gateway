"""Declarative HTTP feature list used by :func:`app.main.create_app`.

The registry owns identity and ordering only. Routers, stores, validation, and
policy stay in their feature modules. ``MCP_FIRST`` and ``FRONTEND_LAST`` are
explicit sentinels: the MCP transport must precede every application route
(FastAPI's own OpenAPI route may come first) and the frontend catch-all must
remain the final route.
"""

from __future__ import annotations

from dataclasses import dataclass
from importlib import import_module
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fastapi import FastAPI
    from fastapi.routing import APIRouter

MCP_FIRST = "mcp_first"
FRONTEND_LAST = "frontend_last"


@dataclass(frozen=True)
class FeatureSpec:
    """One HTTP surface to include in the application."""

    name: str
    module: str
    order: int
    router_attr: str = "router"
    sentinel: str | None = None


# Orders preserve the historical route order, including trusted_cas before the
# generic settings router. Catalog routers are appended from CATALOG_DOMAINS.
BASE_FEATURES: tuple[FeatureSpec, ...] = (
    FeatureSpec("health", "app.api.health", 10),
    FeatureSpec("admin_auth", "app.api.admin_auth", 100),
    FeatureSpec("api_tokens", "app.api.tokens", 105),
    FeatureSpec("setup", "app.api.setup", 110),
    FeatureSpec("oidc_auth", "app.auth.oidc_auth", 120),
    FeatureSpec("mcps", "app.api.mcps", 150),
    FeatureSpec("agents", "app.api.agents", 160),
    FeatureSpec("policies", "app.api.policies", 170),
    # Shares the /api/admin/skills prefix with the hosted catalog router and
    # must be included first: /{entry_id} would otherwise swallow /sources.
    FeatureSpec("skill_sources", "app.api.skill_sources", 139),
    FeatureSpec("trusted_cas", "app.api.trusted_cas", 180),
    FeatureSpec("settings", "app.api.settings", 190),
    FeatureSpec("config", "app.api.config", 200),
    FeatureSpec("approvals", "app.api.approvals", 210),
    FeatureSpec("audit", "app.api.audit_log", 220),
    FeatureSpec("workspaces", "app.api.workspaces", 230),
    FeatureSpec("groups", "app.api.groups", 240),
    FeatureSpec("user_workspaces", "app.api.user_workspaces", 250),
    FeatureSpec("user_resources", "app.api.user_resources", 260),
    FeatureSpec("cache", "app.api.cache_control", 270),
    FeatureSpec("user_agents", "app.api.user_agents", 280),
    FeatureSpec("frontend", "app.frontend", 9999, sentinel=FRONTEND_LAST),
)


def _catalog_features() -> list[FeatureSpec]:
    from app.catalog_registry import CATALOG_DOMAINS

    features: list[FeatureSpec] = []
    for spec in CATALOG_DOMAINS.values():
        admin_order = 130 if spec.name == "mcp_catalog" else 140
        features.append(FeatureSpec(f"{spec.name}_admin", spec.admin_router_module, admin_order))
        if spec.public_router_module is not None:
            features.append(FeatureSpec(f"{spec.name}_public", spec.public_router_module, 20))
    return features


def features() -> tuple[FeatureSpec, ...]:
    """All HTTP features in inclusion order."""
    return tuple(sorted((*BASE_FEATURES, *_catalog_features()), key=lambda spec: spec.order))


def resolve_router(spec: FeatureSpec) -> APIRouter:
    """Import the router declared by a feature; no implementation lives here."""
    return getattr(import_module(spec.module), spec.router_attr)


def include_features(app: FastAPI) -> None:
    """Include every registered router in declaration order.

    API routers also carry the canonical error-envelope response docs so the
    exported OpenAPI snapshot (and the generated frontend types) describe the
    bodies the error handlers actually emit. The frontend catch-all serves
    HTML, not API errors, so it is excluded.
    """
    from app.error_handlers import error_responses

    for spec in features():
        responses = None if spec.sentinel == FRONTEND_LAST else error_responses()
        app.include_router(resolve_router(spec), responses=responses)
