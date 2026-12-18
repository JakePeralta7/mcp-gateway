"""Audit package boundary: audit.record owns the kernel, proxy.audit is a shim."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from mcp_gateway.audit import record as audit_record
from mcp_gateway.proxy import audit as proxy_audit

SOURCE_ROOT = Path(__file__).resolve().parents[2] / "src" / "mcp_gateway"
PROXY_AUDIT = SOURCE_ROOT / "proxy" / "audit.py"

# The request-scoped context and audit API that used to live in proxy.audit.
PUBLIC_KERNEL = (
    "AuditContext",
    "audit_request_context",
    "bind_audit_identity",
    "current_audit_context",
    "details",
    "hash_args",
    "record_audit",
)

# Modules owned by unmerged task branches. Shrink when those branches land.
DEFERRED_IMPORTERS = {
    "mcp_gateway.api.admin_auth",
    "mcp_gateway.api.agents",
    "mcp_gateway.api.mcps",
    "mcp_gateway.api.services",
    "mcp_gateway.api.user_agents",
    "mcp_gateway.auth.oidc_auth",
    "mcp_gateway.cli",
}

SHIM = "mcp_gateway.proxy.audit"


def _is_docstring(node: ast.stmt) -> bool:
    return (
        isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
    )


def _module_name(path: Path) -> str:
    parts = list(path.relative_to(SOURCE_ROOT).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(("mcp_gateway", *parts))


def _containing_package(path: Path) -> str:
    module = _module_name(path)
    if path.name == "__init__.py":
        return module
    return module.rpartition(".")[0]


def _resolved_imports(path: Path) -> set[str]:
    """Fully-qualified names imported by ``path`` (absolute and relative)."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    resolved: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            resolved.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0:
                target = node.module or ""
            else:
                package = _containing_package(path)
                for _ in range(node.level - 1):
                    package = package.rpartition(".")[0]
                target = f"{package}.{node.module}" if node.module else package
            resolved.add(target)
            resolved.update(
                f"{target}.{alias.name}" for alias in node.names if alias.name != "*"
            )
    return resolved


def _imports_shim(path: Path) -> bool:
    return any(
        name == SHIM or name.startswith(f"{SHIM}.") for name in _resolved_imports(path)
    )


def test_audit_record_owns_the_public_kernel() -> None:
    for name in PUBLIC_KERNEL:
        assert hasattr(audit_record, name), name
        assert getattr(proxy_audit, name) is getattr(audit_record, name), name


def test_proxy_audit_is_a_pure_reexport_shim() -> None:
    nodes = ast.parse(PROXY_AUDIT.read_text(encoding="utf-8")).body
    assert nodes, "proxy/audit.py is empty"
    assert _is_docstring(nodes[0]), "proxy/audit.py must start with its module docstring"
    all_assignments = 0
    for node in nodes[1:]:
        if isinstance(node, ast.ImportFrom):
            assert node.level == 0, f"relative re-export: {ast.dump(node)}"
            assert node.module == "mcp_gateway.audit.record", ast.dump(node)
            continue
        if isinstance(node, ast.Assign):
            assert [target.id for target in node.targets if isinstance(target, ast.Name)] == [
                "__all__"
            ], ast.dump(node)
            all_assignments += 1
            continue
        pytest.fail(f"proxy/audit.py must only re-export, found: {ast.dump(node)}")
    assert all_assignments == 1, "proxy/audit.py must define __all__ exactly once"


def test_audit_package_does_not_import_proxy() -> None:
    offenders = {
        _module_name(path): sorted(
            name
            for name in _resolved_imports(path)
            if name == "mcp_gateway.proxy" or name.startswith("mcp_gateway.proxy.")
        )
        for path in (SOURCE_ROOT / "audit").rglob("*.py")
        if any(
            name == "mcp_gateway.proxy" or name.startswith("mcp_gateway.proxy.")
            for name in _resolved_imports(path)
        )
    }
    assert not offenders, offenders


def test_non_proxy_modules_import_audit_record_not_the_shim() -> None:
    violators = {
        _module_name(path)
        for path in SOURCE_ROOT.rglob("*.py")
        if not path.is_relative_to(SOURCE_ROOT / "proxy") and _imports_shim(path)
    }
    assert violators <= DEFERRED_IMPORTERS, (
        "import the audit kernel from mcp_gateway.audit.record instead of "
        f"{SHIM}: {sorted(violators - DEFERRED_IMPORTERS)}"
    )