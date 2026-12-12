"""Static checks for catalog domain wiring."""

from __future__ import annotations

import ast
from pathlib import Path

from mcp_gateway.catalog_registry import CATALOG_DOMAINS
from mcp_gateway.db.revisioned import REVISIONED_RESOURCES
from scripts.architecture.audit import SOURCE_ROOT
from scripts.architecture.composition import _declares_router, _module_name


def _module_path(root: Path, module: str) -> Path:
    relative = module.removeprefix("mcp_gateway.").split(".")
    return root / Path(*relative).with_suffix(".py")


def _declares_attr(path: Path, attr: str) -> bool:
    if not path.exists():
        return False
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == attr for target in node.targets
        ):
            return True
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            if node.target.id == attr:
                return True
    return False


def _declares_function(path: Path, name: str) -> bool:
    if not path.exists():
        return False
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    return any(
        isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name
        for node in tree.body
    )


def check_catalogs(root: Path | None = None) -> list[str]:
    root = root or SOURCE_ROOT
    source_root = root
    violations: list[str] = []

    for name, spec in CATALOG_DOMAINS.items():
        if spec.revision not in REVISIONED_RESOURCES:
            violations.append(f"catalog {name!r} names unknown revision {spec.revision!r}")
        if not _declares_attr(_module_path(source_root, spec.store_module), spec.store_attr):
            violations.append(
                f"catalog {name!r} store {spec.store_module}.{spec.store_attr} is missing"
            )
        if not _declares_function(
            _module_path(source_root, spec.store_module), spec.reload_attr
        ):
            violations.append(
                f"catalog {name!r} reload {spec.store_module}.{spec.reload_attr} is missing"
            )
        for field in ("admin_router_module", "public_router_module"):
            module = getattr(spec, field)
            if module is None:
                continue
            path = _module_path(source_root, module)
            if not _declares_router(path):
                violations.append(f"catalog {name!r} {field} {module!r} has no router")

    registered_routers = {
        spec.admin_router_module for spec in CATALOG_DOMAINS.values()
    } | {
        spec.public_router_module
        for spec in CATALOG_DOMAINS.values()
        if spec.public_router_module is not None
    }
    discovered: set[str] = set()
    for path in source_root.rglob("*.py"):
        module = _module_name(path, source_root)
        if ("catalog" not in module and "skills" not in module) or not _declares_router(path):
            continue
        discovered.add(module)
    for module in sorted(discovered - registered_routers):
        violations.append(f"catalog router module {module!r} has no catalog domain spec")

    return sorted(set(violations))
