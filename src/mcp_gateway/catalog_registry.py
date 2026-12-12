"""Identity and wiring facts for DB-backed catalog domains.

A catalog domain owns validation and storage in its own package. This registry
only names the store snapshot, revisioned resource, and HTTP routers so the app
factory can include them without repeating catalog-specific lifecycle blocks.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CatalogDomainSpec:
    """Declarative wiring for one catalog domain."""

    name: str
    store_module: str
    store_attr: str
    reload_attr: str
    revision: str
    admin_router_module: str
    public_router_module: str | None = None
    reconcile_on_reload: bool = False


CATALOG_DOMAINS: dict[str, CatalogDomainSpec] = {
    spec.name: spec
    for spec in (
        CatalogDomainSpec(
            name="mcp_catalog",
            store_module="mcp_gateway.mcps.catalog_store",
            store_attr="catalog_store",
            reload_attr="reload_on_catalog_notification",
            revision="catalog",
            admin_router_module="mcp_gateway.api.catalog",
            reconcile_on_reload=True,
        ),
        CatalogDomainSpec(
            name="skill_catalog",
            store_module="mcp_gateway.skills.catalog_store",
            store_attr="skill_catalog_store",
            reload_attr="reload_on_skill_catalog_notification",
            revision="skill_catalog",
            admin_router_module="mcp_gateway.api.skills",
            public_router_module="mcp_gateway.skills.http_catalog",
        ),
    )
}
