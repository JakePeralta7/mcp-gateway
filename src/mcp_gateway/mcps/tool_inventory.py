"""Bounded, secret-free views of downstream MCP tools.

Downstream MCP servers are untrusted: a tool name, description or JSON Schema
can be arbitrarily large or malformed. These helpers turn one
``mcp.types.Tool`` into a small JSON-safe row -- bounded text, the D5 tool
class, the four boolean hints only, and an input schema walked under an exact
byte budget instead of being serialized blind. Nothing here reads env, HTTP
headers, container configuration or sessions; callers pass the tool objects
they already hold.
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from mcp.types import Tool

from mcp_gateway.mcps.tool_annotations import annotation_value, classify_tool_class

#: Upstream names/titles are display text, not protocol identifiers, so they
#: are bounded like descriptions instead of being trusted to be short.
MAX_TOOL_NAME_CHARS = 200
MAX_TOOL_TITLE_CHARS = 200
MAX_DESCRIPTION_CHARS = 1000
#: Schema walking limits: depth, per-container entries and bytes per tool.
MAX_SCHEMA_DEPTH = 8
MAX_SCHEMA_CONTAINER_ITEMS = 100
MAX_SCHEMA_BYTES = 8192
#: Byte budget shared by every returned schema in one response.
MAX_TOTAL_SCHEMA_BYTES = 65536
_TRUNCATION_MARKER = "…"


def bounded_text(value: str | None, limit: int) -> str | None:
    """Truncate to ``limit`` characters, ending with an ellipsis when cut."""
    if value is None:
        return None
    if len(value) <= limit:
        return value
    return value[: max(0, limit - 1)] + _TRUNCATION_MARKER


def bounded_description(value: str | None) -> str | None:
    return bounded_text(value, MAX_DESCRIPTION_CHARS)


@dataclass(frozen=True)
class BoundedSchema:
    """A JSON-safe schema slice plus what it cost and whether it was cut."""

    schema: dict[str, Any] | None
    serialized_bytes: int | None
    truncated: bool


@dataclass(frozen=True)
class ToolInventoryEntry:
    """The safe per-tool fields the admin tools endpoint may return."""

    name: str
    title: str | None
    description: str | None
    tool_class: str
    read_only_hint: bool | None
    destructive_hint: bool | None
    idempotent_hint: bool | None
    open_world_hint: bool | None
    input_schema: dict[str, Any] | None
    input_schema_bytes: int | None
    input_schema_truncated: bool


class _BudgetExhausted(Exception):
    """Internal: the next JSON fragment would exceed the byte budget."""


class _UnsupportedValue(Exception):
    """Internal: a schema value is not representable as finite JSON."""


class _Writer:
    """Emits compact JSON while enforcing an exact UTF-8 byte budget.

    Every fragment is measured before it is appended, so ``text()`` is
    guaranteed to fit ``limit`` without ever serializing an unbounded
    upstream object. Containers reserve their closing bracket up front, which
    keeps a partially written container valid after a rollback.
    """

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.used = 0
        self.truncated = False
        self._parts: list[str] = []

    @property
    def room(self) -> int:
        return self.limit - self.used

    def emit(self, text: str) -> None:
        size = len(text.encode("utf-8"))
        if size > self.room:
            self.truncated = True
            raise _BudgetExhausted
        self._parts.append(text)
        self.used += size

    def checkpoint(self) -> tuple[int, int]:
        return len(self._parts), self.used

    def rollback(self, checkpoint: tuple[int, int]) -> None:
        del self._parts[checkpoint[0] :]
        self.used = checkpoint[1]

    def text(self) -> str:
        return "".join(self._parts)


def _write_string(value: str, writer: _Writer, *, allow_truncate: bool = True) -> None:
    encoded = json.dumps(value, ensure_ascii=False)
    if len(encoded.encode("utf-8")) <= writer.room:
        writer.emit(encoded)
        return
    if not allow_truncate:
        writer.truncated = True
        raise _BudgetExhausted
    # A UTF-8 character is at least one byte, so a fitting prefix can never be
    # longer than the remaining budget; binary search avoids copying a huge
    # upstream string over and over.
    available = writer.room
    low, high = 0, min(len(value), available)
    best: str | None = None
    while low <= high:
        middle = (low + high) // 2
        candidate = value[:middle] + _TRUNCATION_MARKER
        size = len(json.dumps(candidate, ensure_ascii=False).encode("utf-8"))
        if size <= available:
            best = candidate
            low = middle + 1
        else:
            high = middle - 1
    if best is None:
        writer.truncated = True
        raise _BudgetExhausted
    writer.truncated = True
    writer.emit(json.dumps(best, ensure_ascii=False))


def _write_object(value: dict[Any, Any], writer: _Writer, depth: int) -> None:
    writer.emit("{")
    writer.limit -= 1  # reserve the closing brace
    written = 0
    try:
        for index, (key, item) in enumerate(value.items()):
            if written >= MAX_SCHEMA_CONTAINER_ITEMS:
                writer.truncated = True
                break
            if not isinstance(key, str):
                raise _UnsupportedValue
            checkpoint = writer.checkpoint()
            try:
                if index:
                    writer.emit(",")
                _write_string(key, writer, allow_truncate=False)
                writer.emit(":")
                _write_value(item, writer, depth + 1)
            except _BudgetExhausted:
                writer.rollback(checkpoint)
                break
            written += 1
    finally:
        writer.limit += 1
    writer.emit("}")


def _write_array(value: list[Any], writer: _Writer, depth: int) -> None:
    writer.emit("[")
    writer.limit -= 1  # reserve the closing bracket
    written = 0
    try:
        for index, item in enumerate(value):
            if written >= MAX_SCHEMA_CONTAINER_ITEMS:
                writer.truncated = True
                break
            checkpoint = writer.checkpoint()
            try:
                if index:
                    writer.emit(",")
                _write_value(item, writer, depth + 1)
            except _BudgetExhausted:
                writer.rollback(checkpoint)
                break
            written += 1
    finally:
        writer.limit += 1
    writer.emit("]")


def _write_value(value: Any, writer: _Writer, depth: int) -> None:
    if depth > MAX_SCHEMA_DEPTH:
        writer.truncated = True
        writer.emit(json.dumps(_TRUNCATION_MARKER))
        return
    if value is None:
        writer.emit("null")
    elif value is True:
        writer.emit("true")
    elif value is False:
        writer.emit("false")
    elif isinstance(value, int):
        writer.emit(str(value))
    elif isinstance(value, float):
        if not math.isfinite(value):
            raise _UnsupportedValue
        writer.emit(json.dumps(value))
    elif isinstance(value, str):
        _write_string(value, writer)
    elif isinstance(value, dict):
        _write_object(value, writer, depth)
    elif isinstance(value, list):
        _write_array(value, writer, depth)
    else:
        raise _UnsupportedValue


def bounded_input_schema(schema: Any, *, max_bytes: int = MAX_SCHEMA_BYTES) -> BoundedSchema:
    """Walk ``schema`` under an exact byte budget.

    Returns the parsed bounded object, its compact serialized size and whether
    anything was cut. A non-object root, a non-JSON value (set, bytes, object,
    NaN) or a schema that cannot fit even its opening brace yields
    ``(None, None, True)`` -- never an exception, so the endpoint cannot 500
    on hostile upstream input.
    """
    if not isinstance(schema, dict) or max_bytes <= 0:
        return BoundedSchema(None, None, True)
    writer = _Writer(max_bytes)
    try:
        _write_value(schema, writer, 0)
        text = writer.text()
        parsed = json.loads(text)
    except _BudgetExhausted, _UnsupportedValue, TypeError, ValueError:
        return BoundedSchema(None, None, True)
    if not isinstance(parsed, dict):
        return BoundedSchema(None, None, True)
    return BoundedSchema(parsed, len(text.encode("utf-8")), writer.truncated)


def inventory_entry(tool: Tool, *, schema_budget: int | None = None) -> ToolInventoryEntry:
    """Build the safe inventory row for one tool.

    ``schema_budget=None`` means the caller did not request schemas (the
    per-tool truncation flag stays false). A requested but exhausted budget
    (``<= 0``) returns no schema with ``input_schema_truncated=True``.
    """
    annotations = getattr(tool, "annotations", None)
    annotation_title = annotations.title if annotations is not None else None
    if schema_budget is None:
        bounded = BoundedSchema(None, None, False)
    elif schema_budget <= 0:
        bounded = BoundedSchema(None, None, True)
    else:
        bounded = bounded_input_schema(tool.input_schema, max_bytes=schema_budget)
    return ToolInventoryEntry(
        name=bounded_text(tool.name, MAX_TOOL_NAME_CHARS) or "",
        title=bounded_text(tool.title or annotation_title, MAX_TOOL_TITLE_CHARS),
        description=bounded_description(tool.description),
        tool_class=classify_tool_class(tool),
        read_only_hint=annotation_value(annotations, "readOnlyHint"),
        destructive_hint=annotation_value(annotations, "destructiveHint"),
        idempotent_hint=annotation_value(annotations, "idempotentHint"),
        open_world_hint=annotation_value(annotations, "openWorldHint"),
        input_schema=bounded.schema,
        input_schema_bytes=bounded.serialized_bytes,
        input_schema_truncated=bounded.truncated,
    )


def inventory_page(
    tools: Iterable[Tool],
    *,
    include_schema: bool,
    total_schema_budget: int = MAX_TOTAL_SCHEMA_BYTES,
) -> list[ToolInventoryEntry]:
    """Build one page of rows sharing a single response-wide byte budget.

    Each row may use at most ``MAX_SCHEMA_BYTES`` and at most what remains
    of ``total_schema_budget``. A row whose share is exhausted returns no
    schema with ``input_schema_truncated=True`` instead of looking complete,
    and the sum of returned ``input_schema_bytes`` never exceeds the total.
    """
    remaining = total_schema_budget
    entries: list[ToolInventoryEntry] = []
    for item in tools:
        budget = min(MAX_SCHEMA_BYTES, remaining) if include_schema else None
        entry = inventory_entry(item, schema_budget=budget)
        if include_schema and entry.input_schema_bytes is not None:
            remaining -= entry.input_schema_bytes
        entries.append(entry)
    return entries
