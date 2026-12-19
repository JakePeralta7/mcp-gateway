"""Ratchet for OOP-16 F9: removed backend dead exports stay removed.

Each name below had exactly one hit in ``src/``/``tests/``/``web/`` at removal
time - its own definition - verified with ``git grep`` on main @ b3661f9.
Reintroducing a definition without a caller fails this test; when a real
caller appears, wire it and drop the entry instead of deleting the call.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

SOURCE_ROOT = Path(__file__).resolve().parents[2] / "src" / "mcp_gateway"

REMOVED_DEAD_EXPORTS = [
    ("auth/dependencies.py", "get_user_workspaces"),
    ("middleware/trace_id.py", "get_trace_id"),
    ("proxy/rbac.py", "clear_grant_cache"),
]

KEPT_NEIGHBOURS = [
    ("auth/dependencies.py", "require_workspace_role"),
    ("middleware/trace_id.py", "get_request_id"),
    ("proxy/rbac.py", "invalidate_grant_cache_for_agents"),
]


def _defined_names(relative_path: str) -> set[str]:
    source = (SOURCE_ROOT / relative_path).read_text(encoding="utf-8")
    tree = ast.parse(source)
    return {
        node.name
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    }


@pytest.mark.parametrize(("relative_path", "name"), REMOVED_DEAD_EXPORTS)
def test_removed_dead_export_stays_removed(relative_path: str, name: str) -> None:
    assert name not in _defined_names(relative_path)


@pytest.mark.parametrize(("relative_path", "name"), KEPT_NEIGHBOURS)
def test_kept_neighbour_is_still_defined(relative_path: str, name: str) -> None:
    assert name in _defined_names(relative_path)
