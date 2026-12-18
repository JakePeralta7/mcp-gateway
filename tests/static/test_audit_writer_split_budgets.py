"""Structural budgets and a frozen public surface for ClickHouseAuditWriter.

Every constant here is an upper bound, never a target: lower it when a
collaborator is extracted, raise it only with a recorded justification in the
task report. These ratchets exist so the OOP-14 split cannot silently grow the
god object or move its public API.
"""

from __future__ import annotations

import ast
from functools import cache
from pathlib import Path

WRITER_PATH = (
    Path(__file__).resolve().parents[2] / "src" / "mcp_gateway" / "audit" / "clickhouse.py"
)

# 1359 lines today; the OOP-14 s1 breaker branch is measured at 1336.
MAX_MODULE_LINES = 1360
# 39 methods today; the s1 breaker branch is measured at 36.
MAX_WRITER_METHODS = 40
# 14 today (excluding self); the split must reduce it.
MAX_CTOR_PARAMS = 14
# 73 lines today (281-353).
MAX_INIT_LINES = 75

EXPECTED_PUBLIC_METHODS = frozenset(
    {
        "audit_readiness",
        "close",
        "drain_spool",
        "init",
        "insert",
        "query",
        "spool_pending_meta",
        "start_relay_task",
        "stop_relay_task",
    }
)

EXPECTED_MODULE_FUNCTIONS = frozenset(
    {
        "_ttl_ddl",
        "_column_type",
        "_normalize_type",
        "column_metadata",
        "_parse_url",
        "_url_without_credentials",
        "get_writer",
        "set_writer",
    }
)

EXPECTED_CLASSES = frozenset({"ClickHouseAuditWriter", "AuditStoreUnavailable"})


@cache
def _module() -> ast.Module:
    return ast.parse(WRITER_PATH.read_text(encoding="utf-8"))


def _writer_class() -> ast.ClassDef:
    for node in _module().body:
        if isinstance(node, ast.ClassDef) and node.name == "ClickHouseAuditWriter":
            return node
    raise AssertionError("ClickHouseAuditWriter is missing from audit/clickhouse.py")


def _writer_methods() -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    return [
        node
        for node in _writer_class().body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]


def test_clickhouse_module_line_budget() -> None:
    text = WRITER_PATH.read_text(encoding="utf-8")
    assert len(text.splitlines()) <= MAX_MODULE_LINES


def test_clickhouse_writer_method_budget() -> None:
    assert len(_writer_methods()) <= MAX_WRITER_METHODS


def test_clickhouse_writer_ctor_param_budget() -> None:
    init = next(node for node in _writer_methods() if node.name == "__init__")
    args = init.args
    params = [
        arg.arg for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs) if arg.arg != "self"
    ]
    assert len(params) <= MAX_CTOR_PARAMS


def test_clickhouse_writer_init_line_budget() -> None:
    init = next(node for node in _writer_methods() if node.name == "__init__")
    assert init.end_lineno is not None and init.lineno is not None
    assert init.end_lineno - init.lineno + 1 <= MAX_INIT_LINES


def test_clickhouse_writer_public_surface_is_frozen() -> None:
    public = {node.name for node in _writer_methods() if not node.name.startswith("_")}
    assert public == EXPECTED_PUBLIC_METHODS


def test_clickhouse_module_functions_are_frozen() -> None:
    functions = {
        node.name
        for node in _module().body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    assert functions == EXPECTED_MODULE_FUNCTIONS


def test_clickhouse_module_classes_are_frozen() -> None:
    classes = {node.name for node in _module().body if isinstance(node, ast.ClassDef)}
    assert classes == EXPECTED_CLASSES
