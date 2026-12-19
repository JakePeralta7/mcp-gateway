"""Structural ratchets for the planned `Gatekeeper` split (OOP-15 F4/F5 safety net).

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
import dataclasses
import functools
from pathlib import Path

from mcp_gateway.proxy.gatekeeper import ToolCallContext, ToolCallOutcome

GATEKEEPER_PATH = (
    Path(__file__).resolve().parents[2] / "src" / "mcp_gateway" / "proxy" / "gatekeeper.py"
)

MAX_MODULE_LINES = 1000  # 996 after the ToolCallPolicy extraction
MAX_CALL_TOOL_LINES = 80  # 70 after the ToolCallPolicy extraction (was 315)
MAX_GATEKEEPER_METHODS = 19  # the primitives 6-tuple collapsed into one method
MAX_CTOR_PARAMS = 4  # manager, db_factory, cache, settings
MAX_INIT_LINES = 44  # 43 today (policy collaborator wiring)

EXPECTED_PUBLIC_METHODS = frozenset(
    {
        "list_catalog",
        "list_tools",
        "list_visible_resources",
        "list_resources_with_hints",
        "list_visible_prompts",
        "resolve_resource_owner",
        "resolve_prompt_owner",
        "call_tool",
    }
)

EXPECTED_MODULE_FUNCTIONS = frozenset({"_error_result", "_gateway_tool_name", "_parse_tool_name"})

EXPECTED_CLASSES = frozenset({"ToolCallOutcome", "ToolCallContext", "Gatekeeper"})

EXPECTED_OUTCOME_FIELDS = (
    "result",
    "status",
    "mcp_id",
    "tool",
    "cached",
    "args_hash",
    "reason",
    "policy_version",
    "tool_class",
    "hitl_confirm_fallback",
)

EXPECTED_CONTEXT_FIELDS = (
    "mcp_id",
    "tool",
    "args_hash",
    "policy_version",
    "tool_class",
    "hitl_confirm_fallback",
)


@functools.cache
def _gatekeeper_tree() -> ast.Module:
    return ast.parse(GATEKEEPER_PATH.read_text(encoding="utf-8"))


def _gatekeeper_class() -> ast.ClassDef:
    return next(
        node
        for node in _gatekeeper_tree().body
        if isinstance(node, ast.ClassDef) and node.name == "Gatekeeper"
    )


def _methods(node: ast.ClassDef) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    return [
        child for child in node.body if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]


def _method(name: str) -> ast.FunctionDef | ast.AsyncFunctionDef:
    return next(method for method in _methods(_gatekeeper_class()) if method.name == name)


def test_gatekeeper_module_line_budget() -> None:
    lines = GATEKEEPER_PATH.read_text(encoding="utf-8").splitlines()
    assert len(lines) <= MAX_MODULE_LINES, (
        f"proxy/gatekeeper.py grew to {len(lines)} lines (budget {MAX_MODULE_LINES}); "
        "extract a collaborator instead of growing the module"
    )


def test_call_tool_line_budget() -> None:
    call_tool = _method("call_tool")
    span = call_tool.end_lineno - call_tool.lineno + 1
    assert span <= MAX_CALL_TOOL_LINES, (
        f"Gatekeeper.call_tool is {span} lines (budget {MAX_CALL_TOOL_LINES}); "
        "extract a policy stage instead of growing it"
    )


def test_gatekeeper_method_budget() -> None:
    count = len(_methods(_gatekeeper_class()))
    assert count <= MAX_GATEKEEPER_METHODS, (
        f"Gatekeeper has {count} methods (budget {MAX_GATEKEEPER_METHODS}); "
        "move a responsibility to a collaborator"
    )


def test_gatekeeper_ctor_param_budget() -> None:
    args = _method("__init__").args
    named = [arg.arg for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs)]
    count = len([name for name in named if name != "self"])
    assert count <= MAX_CTOR_PARAMS, (
        f"Gatekeeper.__init__ takes {count} named parameters (budget {MAX_CTOR_PARAMS}): {named}"
    )


def test_gatekeeper_init_line_budget() -> None:
    init = _method("__init__")
    span = init.end_lineno - init.lineno + 1
    assert span <= MAX_INIT_LINES, (
        f"Gatekeeper.__init__ is {span} lines (budget {MAX_INIT_LINES}); "
        "move setup into a collaborator"
    )


def test_gatekeeper_public_surface_is_frozen() -> None:
    methods = {m.name for m in _methods(_gatekeeper_class()) if not m.name.startswith("_")}
    assert methods == EXPECTED_PUBLIC_METHODS, (
        "Gatekeeper public surface changed; update the golden only for a "
        f"deliberate API change. Added: {sorted(methods - EXPECTED_PUBLIC_METHODS)}; "
        f"removed: {sorted(EXPECTED_PUBLIC_METHODS - methods)}"
    )


def test_gatekeeper_module_functions_are_frozen() -> None:
    functions = {
        node.name
        for node in _gatekeeper_tree().body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    assert functions == EXPECTED_MODULE_FUNCTIONS, (
        "module-level helpers moved or changed; update the golden when the "
        f"split relocates them. Added: {sorted(functions - EXPECTED_MODULE_FUNCTIONS)}; "
        f"removed: {sorted(EXPECTED_MODULE_FUNCTIONS - functions)}"
    )


def test_gatekeeper_module_classes_are_preserved() -> None:
    classes = {node.name for node in _gatekeeper_tree().body if isinstance(node, ast.ClassDef)}
    assert EXPECTED_CLASSES <= classes, (
        "proxy/gatekeeper.py lost a class; the split may add collaborators but "
        f"must keep these. Missing: {sorted(EXPECTED_CLASSES - classes)}"
    )


def test_tool_call_outcome_fields_are_frozen() -> None:
    fields = tuple(field.name for field in dataclasses.fields(ToolCallOutcome))
    assert fields == EXPECTED_OUTCOME_FIELDS, (
        "ToolCallOutcome contract changed; the audit trail depends on it. "
        f"Added: {sorted(set(fields) - set(EXPECTED_OUTCOME_FIELDS))}; "
        f"removed: {sorted(set(EXPECTED_OUTCOME_FIELDS) - set(fields))}"
    )


def test_tool_call_context_fields_are_frozen() -> None:
    fields = tuple(field.name for field in dataclasses.fields(ToolCallContext))
    assert fields == EXPECTED_CONTEXT_FIELDS, (
        "ToolCallContext contract changed; every denied/error branch depends on it. "
        f"Added: {sorted(set(fields) - set(EXPECTED_CONTEXT_FIELDS))}; "
        f"removed: {sorted(set(EXPECTED_CONTEXT_FIELDS) - set(fields))}"
    )
