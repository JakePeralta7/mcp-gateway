"""Helpers for MCP tool annotations across SDK field and alias names.

MCP SDK 2 exposes annotation values as snake_case Pydantic fields (for example
``read_only_hint``) while catalog entries and the wire format use the camelCase
aliases (``readOnlyHint``). Pydantic accepts aliases on construction, but not
via :func:`setattr`, so callers must translate before mutating an existing
annotation object.
"""

from __future__ import annotations

from typing import Any

from mcp.types import ToolAnnotations

_FIELD_NAMES: dict[str, str] | None = None


def _field_names() -> dict[str, str]:
    """Map both field names and aliases to the concrete SDK field name."""
    global _FIELD_NAMES
    if _FIELD_NAMES is None:
        names: dict[str, str] = {}
        for field_name, field in ToolAnnotations.model_fields.items():
            names[field_name] = field_name
            if field.alias:
                names[field.alias] = field_name
        _FIELD_NAMES = names
    return _FIELD_NAMES


def annotation_field_name(key: str) -> str:
    """Resolve a catalog/wire annotation key to the SDK model field name."""
    try:
        return _field_names()[key]
    except KeyError:
        raise ValueError(f"unknown tool annotation {key!r}") from None


def apply_annotations(annotations: ToolAnnotations, values: dict[str, bool]) -> None:
    """Overlay catalog annotation values onto an SDK annotation object."""
    for key, value in values.items():
        setattr(annotations, annotation_field_name(key), value)


def annotation_value(annotations: ToolAnnotations | None, key: str) -> bool | None:
    """Read an annotation value by field name or camelCase alias."""
    if annotations is None:
        return None
    return getattr(annotations, annotation_field_name(key), None)


TOOL_CLASSES: tuple[str, ...] = ("read", "write", "destructive")


def classify_tool_class(tool: Any | None) -> str:
    """Classify a native tool into read / write / destructive (D5).

    Annotations live on the tool objects handle.tools carries
    (types.Tool.annotations, an mcp.types.ToolAnnotations):
    destructiveHint is True => destructive, else readOnlyHint is True
    => read, otherwise write. Missing annotations (or a tool without
    them) classify as write, never read, so an unannotated tool cannot
    enter a read-class grant. Destructive wins over read when both
    hints are set.
    """
    annotations = getattr(tool, "annotations", None) if tool is not None else None
    if annotation_value(annotations, "destructiveHint") is True:
        return "destructive"
    if annotation_value(annotations, "readOnlyHint") is True:
        return "read"
    return "write"


def false_to_true_flips(annotations: ToolAnnotations | None, values: dict[str, bool]) -> list[str]:
    """Catalog keys that would flip an explicit downstream ``False`` to ``True``.

    Only an explicit ``False`` counts: an unset hint (``None``, or no
    annotations at all) means the downstream MCP declared nothing, so a
    catalog value filling it in is not an override of a stated position.
    Flipping ``False`` to ``True`` is the dangerous direction (a tool the
    MCP said is destructive/writable suddenly reads as safe), so callers
    surface it loudly instead of applying it silently.
    """
    if annotations is None:
        return []
    return [
        key
        for key, value in values.items()
        if value is True and annotation_value(annotations, key) is False
    ]
