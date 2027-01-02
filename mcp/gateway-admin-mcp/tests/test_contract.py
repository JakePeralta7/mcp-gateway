"""OpenAPI-derived allowlist equality: every tool is a public operation.

The committed public contract (``contracts/openapi-v1.json``) is the source of
truth. These tests prove the MCP covers exactly the public operations minus
the documented exclusions, and that no forbidden family is reachable.
"""

from __future__ import annotations

import json
from pathlib import Path

from gateway_admin_mcp import allowlist

ROOT = Path(__file__).resolve().parents[3]
CONTRACT_PATH = ROOT / "contracts" / "openapi-v1.json"

_HTTP_METHODS = {"get", "post", "put", "patch", "delete", "head", "options", "trace"}


def public_operations() -> dict[str, str]:
    """Map operation id -> path (relative to /api/v1) from the public contract."""
    document = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
    operations: dict[str, str] = {}
    for path, item in document["paths"].items():
        relative = path.removeprefix("/api/v1")
        for method, operation in item.items():
            if method not in _HTTP_METHODS:
                continue
            operation_id = operation["operationId"]
            assert operation_id not in operations
            operations[operation_id] = relative
    return operations


def test_contract_is_the_hardened_public_surface() -> None:
    operations = public_operations()
    assert len(operations) == 57
    assert "deleteAdminCache" in operations
    assert "getMe" in operations


def test_tools_cover_exactly_the_public_operations_minus_exclusions() -> None:
    expected = set(public_operations()) - set(allowlist.EXCLUDED_OPERATIONS)
    assert allowlist.ALLOWED_OPERATION_IDS == expected
    assert len(allowlist.TOOL_SPECS) == 56


def test_contract_excludes_every_forbidden_family() -> None:
    """Public contract never exposes a forbidden family; fails if a forbidden path appears."""
    operations = public_operations()
    for path in operations.values():
        for prefix in allowlist.FORBIDDEN_PATH_PREFIXES:
            assert not path.startswith(prefix), path
        for suffix in allowlist.FORBIDDEN_PATH_SUFFIXES:
            assert not path.endswith(suffix), path
    assert not any(path.endswith("/tokens") for path in operations.values())
    assert "postAdminAuditQuery" not in operations
    for spec in allowlist.WRITE_SPECS:
        path = operations[spec.operation_id]
        for prefix in allowlist.FORBIDDEN_WRITE_PREFIXES:
            assert not path.startswith(prefix), f"{spec.name} writes {path}"
