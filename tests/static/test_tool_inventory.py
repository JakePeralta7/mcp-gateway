"""Service-free coverage for the bounded MCP tool inventory helpers (C3).

Fabricated ``mcp.types.Tool`` objects only: no database, manager, Docker or
network. The tests pin the D5 class mapping, text/schema bounds, hostile
upstream schemas, and the exact safe field set.
"""

from __future__ import annotations

import dataclasses
import json
from typing import Any

import mcp.types as types

from mcp_gateway.mcps.tool_inventory import (
    MAX_DESCRIPTION_CHARS,
    MAX_SCHEMA_BYTES,
    MAX_SCHEMA_CONTAINER_ITEMS,
    MAX_SCHEMA_DEPTH,
    MAX_TOOL_NAME_CHARS,
    MAX_TOTAL_SCHEMA_BYTES,
    ToolInventoryEntry,
    bounded_input_schema,
    inventory_entry,
    inventory_page,
)


def _tool(
    name: str = "echo",
    *,
    description: str | None = None,
    schema: Any | None = None,
    title: str | None = None,
    **hints: bool,
) -> types.Tool:
    kwargs: dict[str, Any] = {}
    if hints:
        kwargs["annotations"] = types.ToolAnnotations(**hints)
    return types.Tool(
        name=name,
        title=title,
        description=description,
        input_schema={"type": "object"} if schema is None else schema,
        **kwargs,
    )


# -- class + hints ----------------------------------------------------------


def test_tool_class_matches_rbac_classifier() -> None:
    assert inventory_entry(_tool(readOnlyHint=True)).tool_class == "read"
    assert inventory_entry(_tool(readOnlyHint=False)).tool_class == "write"
    assert inventory_entry(_tool(destructiveHint=True)).tool_class == "destructive"
    # Destructive wins over read, and an unannotated tool is write, never read.
    assert inventory_entry(_tool(readOnlyHint=True, destructiveHint=True)).tool_class == (
        "destructive"
    )
    assert inventory_entry(_tool()).tool_class == "write"


def test_only_the_four_boolean_hints_are_exposed() -> None:
    entry = inventory_entry(_tool(readOnlyHint=True, idempotentHint=True, openWorldHint=False))
    assert entry.read_only_hint is True
    assert entry.idempotent_hint is True
    assert entry.open_world_hint is False
    # Unset hints stay None (never fabricated), and destructive stays distinct.
    assert entry.destructive_hint is None

    destructive = inventory_entry(_tool(destructiveHint=True))
    assert destructive.destructive_hint is True
    assert destructive.read_only_hint is None


def test_title_prefers_tool_title_then_annotation_title() -> None:
    assert inventory_entry(_tool(title="Tool title")).title == "Tool title"
    annotated = _tool()
    annotated.annotations = types.ToolAnnotations(title="Annotation title")
    assert inventory_entry(annotated).title == "Annotation title"
    assert inventory_entry(_tool()).title is None


# -- text bounds ------------------------------------------------------------


def test_description_is_bounded_with_an_ellipsis() -> None:
    long_description = "a" * (MAX_DESCRIPTION_CHARS + 500)
    entry = inventory_entry(_tool(description=long_description))
    assert entry.description is not None
    assert len(entry.description) == MAX_DESCRIPTION_CHARS
    assert entry.description.endswith("…")
    assert inventory_entry(_tool(description="short")).description == "short"
    assert inventory_entry(_tool()).description is None


def test_upstream_name_and_title_are_bounded() -> None:
    entry = inventory_entry(_tool(name="n" * 500, title="t" * 500))
    assert entry.name is not None and len(entry.name) == MAX_TOOL_NAME_CHARS
    assert entry.title is not None and len(entry.title) == 200


# -- schema bounds ----------------------------------------------------------


def test_deep_nesting_is_depth_capped_and_valid_json() -> None:
    schema: dict[str, Any] = {"type": "object"}
    cursor = schema
    for _ in range(MAX_SCHEMA_DEPTH + 5):
        child: dict[str, Any] = {}
        cursor["properties"] = {"nested": child}
        cursor = child

    result = bounded_input_schema(schema)
    assert result.schema is not None
    assert result.truncated is True
    assert result.serialized_bytes is not None
    assert result.serialized_bytes <= MAX_SCHEMA_BYTES
    json.dumps(result.schema)  # must stay JSON-safe


def test_cyclic_schema_terminates() -> None:
    cyclic: dict[str, Any] = {"type": "object"}
    cyclic["self"] = cyclic
    result = bounded_input_schema(cyclic)
    assert result.schema is not None
    assert result.truncated is True
    assert result.serialized_bytes is not None
    assert result.serialized_bytes <= MAX_SCHEMA_BYTES


def test_huge_string_is_truncated_inside_the_budget() -> None:
    result = bounded_input_schema({"type": "object", "description": "x" * 1_000_000})
    assert result.schema is not None
    assert result.truncated is True
    assert result.serialized_bytes is not None
    assert result.serialized_bytes <= MAX_SCHEMA_BYTES
    assert len(result.schema["description"]) < 1_000_000


def test_huge_container_is_item_capped() -> None:
    schema = {
        "type": "object",
        "properties": {f"key{i}": {"type": "string"} for i in range(5000)},
    }
    result = bounded_input_schema(schema)
    assert result.schema is not None
    properties = result.schema["properties"]
    assert isinstance(properties, dict)
    assert len(properties) <= MAX_SCHEMA_CONTAINER_ITEMS
    assert result.truncated is True
    assert result.serialized_bytes is not None
    assert result.serialized_bytes <= MAX_SCHEMA_BYTES


def test_small_budget_never_overshoots() -> None:
    schema = {"type": "object", "properties": {"a": {"type": "string"}}}
    for budget in (1, 2, 8, 32, 64):
        result = bounded_input_schema(schema, max_bytes=budget)
        if result.schema is not None:
            assert result.serialized_bytes is not None
            assert result.serialized_bytes <= budget
        else:
            assert result.serialized_bytes is None
            assert result.truncated is True


def test_non_serializable_schema_returns_null_never_raises() -> None:
    hostile = [
        {"type": "object", "properties": {"x": {1, 2}}},
        {"const": object()},
        {"enum": [float("nan")]},
        {"default": b"bytes"},
        {1: "non-string key"},
    ]
    for schema in hostile:
        result = bounded_input_schema(schema)
        assert result.schema is None
        assert result.serialized_bytes is None
        assert result.truncated is True


def test_non_object_schema_returns_null() -> None:
    for schema in ([], "text", None, 42):
        result = bounded_input_schema(schema)
        assert result.schema is None
        assert result.truncated is True


def test_exact_schema_bytes_are_reported() -> None:
    result = bounded_input_schema({"type": "object"})
    assert result.schema == {"type": "object"}
    assert result.truncated is False
    assert result.serialized_bytes == len('{"type":"object"}')


# -- inventory entry composition -------------------------------------------


def test_schema_budget_states() -> None:
    not_requested = inventory_entry(_tool())
    assert not_requested.input_schema is None
    assert not_requested.input_schema_bytes is None
    assert not_requested.input_schema_truncated is False

    exhausted = inventory_entry(_tool(), schema_budget=0)
    assert exhausted.input_schema is None
    assert exhausted.input_schema_truncated is True

    included = inventory_entry(_tool(), schema_budget=MAX_SCHEMA_BYTES)
    assert included.input_schema == {"type": "object"}
    assert included.input_schema_bytes == len('{"type":"object"}')
    assert included.input_schema_truncated is False


def test_entry_fields_are_exactly_the_safe_set() -> None:
    fields = {field.name for field in dataclasses.fields(ToolInventoryEntry)}
    assert fields == {
        "name",
        "title",
        "description",
        "tool_class",
        "read_only_hint",
        "destructive_hint",
        "idempotent_hint",
        "open_world_hint",
        "input_schema",
        "input_schema_bytes",
        "input_schema_truncated",
    }
    for forbidden in ("output_schema", "meta", "icons", "annotations", "execution"):
        assert forbidden not in fields


def test_output_schema_and_meta_are_never_copied() -> None:
    tool = _tool()
    tool.output_schema = {"secret": "output-marker"}
    tool.meta = {"secret": "meta-marker"}
    entry = inventory_entry(tool, schema_budget=MAX_SCHEMA_BYTES)
    rendered = json.dumps(dataclasses.asdict(entry))
    assert "output-marker" not in rendered
    assert "meta-marker" not in rendered


# -- page-wide total budget ------------------------------------------------


def test_page_shares_one_total_schema_budget() -> None:
    tools = [
        _tool(name=f"tool{i}", schema={"type": "object", "description": "x" * 4000})
        for i in range(4)
    ]
    entries = inventory_page(tools, include_schema=True, total_schema_budget=200)
    sizes = [entry.input_schema_bytes or 0 for entry in entries]
    assert sum(sizes) <= 200
    # The first row may spend the budget; later rows see only the remainder
    # and must report truncation rather than look complete.
    assert entries[0].input_schema is not None
    assert entries[-1].input_schema_truncated is True
    assert entries[-1].input_schema_bytes is None or entries[-1].input_schema_bytes < 8192


def test_page_defaults_to_the_response_cap() -> None:
    tools = [
        _tool(name=f"tool{i}", schema={"type": "object", "description": "x" * 4000})
        for i in range(20)
    ]
    entries = inventory_page(tools, include_schema=True)
    total = sum(entry.input_schema_bytes or 0 for entry in entries)
    assert total <= MAX_TOTAL_SCHEMA_BYTES
    assert any(entry.input_schema_truncated for entry in entries)


def test_page_without_schemas_keeps_flags_clear() -> None:
    entries = inventory_page([_tool(), _tool(name="second")], include_schema=False)
    assert [entry.input_schema for entry in entries] == [None, None]
    assert all(entry.input_schema_truncated is False for entry in entries)
