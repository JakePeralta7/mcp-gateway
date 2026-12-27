"""Static checks for catalog domain wiring."""

from __future__ import annotations

from pathlib import Path

from app.catalog_registry import CATALOG_DOMAINS
from app.db.revisioned import REVISIONED_RESOURCES
from scripts.architecture._ast import (
    SOURCE_ROOT,
    declares_attr,
    declares_function,
    declares_router,
    module_name,
    module_path,
)


def check_catalogs(root: Path | None = None) -> list[str]:
    root = root or SOURCE_ROOT
    source_root = root
    violations: list[str] = []

    for name, spec in CATALOG_DOMAINS.items():
        if spec.revision not in REVISIONED_RESOURCES:
            violations.append(f"catalog {name!r} names unknown revision {spec.revision!r}")
        store_path = module_path(source_root, spec.store_module)
        if not declares_attr(store_path, spec.store_attr):
            violations.append(
                f"catalog {name!r} store {spec.store_module}.{spec.store_attr} is missing"
            )
        if not declares_function(store_path, spec.reload_attr):
            violations.append(
                f"catalog {name!r} reload {spec.store_module}.{spec.reload_attr} is missing"
            )
        for field in ("admin_router_module", "public_router_module"):
            module = getattr(spec, field)
            if module is None:
                continue
            if not declares_router(module_path(source_root, module)):
                violations.append(f"catalog {name!r} {field} {module!r} has no router")

    registered_routers = {spec.admin_router_module for spec in CATALOG_DOMAINS.values()} | {
        spec.public_router_module
        for spec in CATALOG_DOMAINS.values()
        if spec.public_router_module is not None
    }
    discovered: set[str] = set()
    for path in source_root.rglob("*.py"):
        module = module_name(source_root, path)
        if ("catalog" not in module and "skills" not in module) or not declares_router(path):
            continue
        discovered.add(module)
    for module in sorted(discovered - registered_routers):
        violations.append(f"catalog router module {module!r} has no catalog domain spec")

    return sorted(set(violations))
