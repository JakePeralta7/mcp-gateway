"""Structural ratchets for the planned `McpManager` split (OOP-13 F1 safety net).

Every constant in this module is an **upper bound, never a target**: lower it
when a collaborator is extracted, raise it only with a recorded justification
in the task report. The public surface, module function and class sets are
exact goldens -- a deliberate change to them is the ratchet working, not a
failure, and must be recorded in the same report.

Parsed once with `ast` (never regex) so the assertions describe structure,
not formatting.
"""

from __future__ import annotations

import ast
import functools
from pathlib import Path

MANAGER_PATH = Path(__file__).resolve().parents[2] / "src" / "mcp_gateway" / "mcps" / "manager.py"

MAX_MODULE_LINES = 2100  # 2039 today (audit count); headroom for in-flight manager branches
MAX_MANAGER_METHODS = 78  # 74 today; BE-09 reserves pull_image/container_logs (+2)
MAX_INIT_STATE_ATTRS = 21  # 21 today; exact - no in-flight branch adds state
# Measured 5 on base 6de5d13 (handle.status = ... in manager.py). The brief
# said 8, but the exact-form count is 5; keeping 8 would let a new write slip
# through. OOP-13's acceptance target is 0, so this only ever shrinks.
MAX_HANDLE_STATUS_WRITES = 5

EXPECTED_PUBLIC_METHODS = frozenset(
    {
        "started",
        "set_tools_changed_hook",
        "set_resources_changed_hook",
        "set_prompts_changed_hook",
        "set_resource_updated_hook",
        "set_ca_bundle_path",
        "reconcile",
        "tick",
        "start",
        "sweep_containers",
        "pull_image",
        "container_logs",
        "shutdown",
        "disconnect",
        "reconnect",
        "delete_runtime",
        "resolve_endpoint",
        "connected_handles",
        "handle_by_namespace",
        "handle",
        "capture_tool_map",
        "status_all",
        "call_tool",
        "read_resource",
        "get_prompt",
        "downstream_subscribe_resource",
        "downstream_unsubscribe_resource",
        "test_connection",
        "preflight_connection",
    }
)

EXPECTED_MODULE_FUNCTIONS = frozenset(
    {
        "_modern_listen",
        "_invalid_tool_name_reason",
        "_tool_definition_hash",
        "_definition_hash",
        "diagnostic_for_exception",
    }
)

EXPECTED_CLASSES = frozenset({"McpManager"})


@functools.cache
def _manager_tree() -> ast.Module:
    return ast.parse(MANAGER_PATH.read_text(encoding="utf-8"))


def _manager_class() -> ast.ClassDef:
    return next(
        node
        for node in _manager_tree().body
        if isinstance(node, ast.ClassDef) and node.name == "McpManager"
    )


def _methods(node: ast.ClassDef) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    return [
        child for child in node.body if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]


def _assignment_targets(node: ast.AST) -> list[ast.expr]:
    if isinstance(node, ast.Assign):
        return list(node.targets)
    if isinstance(node, ast.AnnAssign):
        return [node.target]
    return []


def _init_state_attrs() -> set[str]:
    init = next(m for m in _methods(_manager_class()) if m.name == "__init__")
    attrs: set[str] = set()
    for node in ast.walk(init):
        for target in _assignment_targets(node):
            if (
                isinstance(target, ast.Attribute)
                and isinstance(target.value, ast.Name)
                and target.value.id == "self"
            ):
                attrs.add(target.attr)
    return attrs


def _handle_status_writes() -> int:
    count = 0
    for node in ast.walk(_manager_tree()):
        for target in _assignment_targets(node):
            if (
                isinstance(target, ast.Attribute)
                and target.attr == "status"
                and isinstance(target.value, ast.Name)
                and target.value.id == "handle"
            ):
                count += 1
    return count


def test_manager_module_line_budget() -> None:
    lines = MANAGER_PATH.read_text(encoding="utf-8").splitlines()
    assert len(lines) <= MAX_MODULE_LINES, (
        f"mcps/manager.py grew to {len(lines)} lines (budget {MAX_MODULE_LINES}); "
        "extract a collaborator instead of growing the god object"
    )


def test_mcp_manager_method_budget() -> None:
    count = len(_methods(_manager_class()))
    assert count <= MAX_MANAGER_METHODS, (
        f"McpManager has {count} methods (budget {MAX_MANAGER_METHODS}); "
        "move a responsibility to a collaborator"
    )


def test_mcp_manager_init_state_budget() -> None:
    attrs = _init_state_attrs()
    assert len(attrs) <= MAX_INIT_STATE_ATTRS, (
        f"McpManager.__init__ stores {len(attrs)} attributes "
        f"(budget {MAX_INIT_STATE_ATTRS}): {sorted(attrs)}"
    )


def test_mcp_manager_public_surface_is_frozen() -> None:
    methods = {m.name for m in _methods(_manager_class()) if not m.name.startswith("_")}
    assert methods == EXPECTED_PUBLIC_METHODS, (
        "McpManager public surface changed; update the golden only for a "
        f"deliberate API change. Added: {sorted(methods - EXPECTED_PUBLIC_METHODS)}; "
        f"removed: {sorted(EXPECTED_PUBLIC_METHODS - methods)}"
    )


def test_manager_module_functions_are_frozen() -> None:
    functions = {
        node.name
        for node in _manager_tree().body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    assert functions == EXPECTED_MODULE_FUNCTIONS, (
        "module-level helpers moved or changed; update the golden when the "
        f"split relocates them. Added: {sorted(functions - EXPECTED_MODULE_FUNCTIONS)}; "
        f"removed: {sorted(EXPECTED_MODULE_FUNCTIONS - functions)}"
    )


def test_manager_module_classes_are_frozen() -> None:
    classes = {node.name for node in _manager_tree().body if isinstance(node, ast.ClassDef)}
    assert classes == EXPECTED_CLASSES, (
        "mcps/manager.py should host McpManager only; extract classes to "
        f"collaborator modules. Found: {sorted(classes)}"
    )


def test_handle_status_writes_only_shrink() -> None:
    count = _handle_status_writes()
    assert count <= MAX_HANDLE_STATUS_WRITES, (
        f"{count} handle.status assignments in mcps/manager.py "
        f"(budget {MAX_HANDLE_STATUS_WRITES}); status belongs to McpHandle"
    )
