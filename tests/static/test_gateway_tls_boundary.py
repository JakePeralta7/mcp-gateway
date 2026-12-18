"""Boundary ratchet: gateway OIDC TLS trust belongs to security.tls.

Service-free: parses sources, imports no services.
"""

from __future__ import annotations

import ast
from pathlib import Path

from mcp_gateway.mcps import ca_bundle
from mcp_gateway.security import tls
from mcp_gateway.security.tls import oidc_ssl_verify, set_gateway_ca_bundle

SOURCE_ROOT = Path(__file__).resolve().parents[2] / "src" / "mcp_gateway"

# Modules owned by unmerged task branches. Shrink when those branches land.
DEFERRED_IMPORTERS = {"mcp_gateway.auth.oidc_auth"}


def _module_name(path: Path) -> str:
    relative = path.resolve().relative_to(SOURCE_ROOT.resolve()).with_suffix("")
    parts = list(relative.parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(["mcp_gateway", *parts])


def _resolved_imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    package = _module_name(path).rpartition(".")[0]
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0:
                base = node.module or ""
            else:
                parts = package.split(".")
                base = ".".join(parts[: len(parts) - (node.level - 1)])
                if node.module:
                    base = f"{base}.{node.module}" if base else node.module
            modules.add(base)
            modules.update(f"{base}.{alias.name}" for alias in node.names)
    return modules


def _imports(resolved: set[str], target: str) -> bool:
    return any(module == target or module.startswith(f"{target}.") for module in resolved)


def test_security_tls_owns_the_gateway_trust() -> None:
    assert tls.oidc_ssl_verify is oidc_ssl_verify
    assert tls.set_gateway_ca_bundle is set_gateway_ca_bundle
    assert ca_bundle.oidc_ssl_verify is oidc_ssl_verify
    assert ca_bundle.set_gateway_ca_bundle is set_gateway_ca_bundle


def test_mcps_ca_bundle_is_a_reexport_shim_for_gateway_trust() -> None:
    tree = ast.parse(
        (SOURCE_ROOT / "mcps" / "ca_bundle.py").read_text(encoding="utf-8"),
        filename="mcps/ca_bundle.py",
    )
    owned = {"_gateway_ca_bundle", "set_gateway_ca_bundle", "oidc_ssl_verify"}
    for node in tree.body:
        if isinstance(node, ast.Assign | ast.AnnAssign):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name) and target.id in owned:
                    raise AssertionError(f"ca_bundle.py still defines {target.id}")
        if isinstance(node, ast.FunctionDef) and node.name in owned:
            raise AssertionError(f"ca_bundle.py still defines {node.name}()")

    sources = {
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and any(alias.name in owned for alias in node.names)
    }
    assert sources == {"mcp_gateway.security.tls"}


def test_gateway_tls_module_is_neutral() -> None:
    resolved = _resolved_imports(SOURCE_ROOT / "security" / "tls.py")
    assert not {
        module
        for module in resolved
        if module == "mcp_gateway.mcps" or module.startswith("mcp_gateway.mcps.")
    }
    assert not {module for module in resolved if module.startswith("mcp_gateway.auth")}


def test_auth_modules_import_security_tls_not_mcps_ca_bundle() -> None:
    violators = {
        _module_name(path)
        for path in (SOURCE_ROOT / "auth").rglob("*.py")
        if _imports(_resolved_imports(path), "mcp_gateway.mcps.ca_bundle")
    }
    extra = sorted(violators - DEFERRED_IMPORTERS)
    assert violators <= DEFERRED_IMPORTERS, f"unexpected mcps.ca_bundle importers: {extra}"
