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


def _is_docstring(node: ast.stmt) -> bool:
    return (
        isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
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
