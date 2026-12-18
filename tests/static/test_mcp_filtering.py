"""Unit tests for the pure filtering/annotation helpers in mcps/filtering.py.

These pin the behavior moved out of McpManager (OOP-13 F1) so the extraction
stays behavior-preserving: same guards, same order, same first-occurrence
dedupe, same warning message strings and extras, same annotation flips.
No DB, network, runtime or McpHandle is constructed here.
"""

from __future__ import annotations

import logging

from mcp.types import Prompt, Resource, ResourceTemplate, Tool, ToolAnnotations

from mcp_gateway.mcps.filtering import (
    apply_catalog_annotations,
    filter_invalid_tool_names,
    filter_namespaceable_resources,
    filter_namespaceable_templates,
    filter_prompts,
)


def _tool(name: str, annotations: ToolAnnotations | None = None) -> Tool:
    return Tool(name=name, inputSchema={"type": "object"}, annotations=annotations)


def test_filter_namespaceable_resources_drops_schemeless_and_duplicates(caplog) -> None:
    first = Resource(uri="file:///a", name="a")
    resources = [
        first,
        Resource(uri="file:///a", name="dup"),
        Resource(uri="no-scheme", name="bad"),
    ]
    with caplog.at_level(logging.WARNING):
        result = filter_namespaceable_resources(mcp_id=7, mcp_name="seven", resources=resources)
    assert result == [first]
    warnings = [r for r in caplog.records if r.msg == "invalid_resource_uri_skipped"]
    assert len(warnings) == 1
    assert warnings[0].resource_uri == "no-scheme"
    assert warnings[0].mcp_id == 7
    assert warnings[0].mcp_name == "seven"


def test_filter_namespaceable_templates_drops_schemeless_and_duplicates(caplog) -> None:
    first = ResourceTemplate(uriTemplate="file:///{path}", name="t")
    templates = [
        first,
        ResourceTemplate(uriTemplate="file:///{path}", name="dup"),
        ResourceTemplate(uriTemplate="no-scheme/{path}", name="bad"),
    ]
    with caplog.at_level(logging.WARNING):
        result = filter_namespaceable_templates(mcp_id=7, mcp_name="seven", templates=templates)
    assert result == [first]
    warnings = [r for r in caplog.records if r.msg == "invalid_resource_template_skipped"]
    assert len(warnings) == 1
    assert warnings[0].resource_uri_template == "no-scheme/{path}"


def test_filter_prompts_drops_empty_and_duplicate_names(caplog) -> None:
    first = Prompt(name="p")
    prompts = [first, Prompt(name=""), Prompt(name="p")]
    with caplog.at_level(logging.WARNING):
        result = filter_prompts(mcp_id=7, mcp_name="seven", prompts=prompts)
    assert result == [first]
    warnings = [r for r in caplog.records if r.msg == "invalid_prompt_name_skipped"]
    assert len(warnings) == 1
    assert warnings[0].prompt_name == ""


def test_filter_invalid_tool_names_drops_unnameable(caplog) -> None:
    echoes = _tool("echo")
    tools = [echoes, _tool("bad name"), _tool("a" * 124)]
    with caplog.at_level(logging.WARNING):
        result = filter_invalid_tool_names(
            ws_slug="ws", slug="mcp", mcp_id=7, mcp_name="seven", tools=tools
        )
    assert result == [echoes]
    warnings = [r for r in caplog.records if r.msg == "invalid_tool_name_skipped"]
    assert len(warnings) == 2
    assert all(r.reason for r in warnings)
    assert {r.tool_name for r in warnings} == {"bad name", "a" * 124}


def test_filter_invalid_tool_names_keeps_long_but_valid() -> None:
    long_tool = _tool("a" * 100)
    result = filter_invalid_tool_names(
        ws_slug="ws", slug="mcp", mcp_id=7, mcp_name="seven", tools=[long_tool]
    )
    assert result == [long_tool]


def test_apply_catalog_annotations_noop_without_catalog() -> None:
    tool = _tool("echo")
    result = apply_catalog_annotations(
        mcp_id=7, mcp_name="seven", tools=[tool], catalog_annotations={}
    )
    assert result == []
    assert tool.annotations is None


def test_apply_catalog_annotations_falls_back_to_default() -> None:
    tool = _tool("echo")
    apply_catalog_annotations(
        mcp_id=7,
        mcp_name="seven",
        tools=[tool],
        catalog_annotations={"default": {"readOnlyHint": True}},
    )
    assert tool.annotations is not None
    assert tool.annotations.read_only_hint is True


def test_apply_catalog_annotations_exact_name_wins_over_default() -> None:
    tool = _tool("echo")
    apply_catalog_annotations(
        mcp_id=7,
        mcp_name="seven",
        tools=[tool],
        catalog_annotations={
            "default": {"readOnlyHint": True},
            "echo": {"readOnlyHint": False},
        },
    )
    assert tool.annotations is not None
    assert tool.annotations.read_only_hint is False


def test_apply_catalog_annotations_reports_false_to_true_flips(caplog) -> None:
    tool = _tool("echo", ToolAnnotations(readOnlyHint=False))
    with caplog.at_level(logging.WARNING):
        result = apply_catalog_annotations(
            mcp_id=7,
            mcp_name="seven",
            tools=[tool],
            catalog_annotations={"echo": {"readOnlyHint": True}},
        )
    assert result == [("echo", "readOnlyHint")]
    assert tool.annotations is not None
    assert tool.annotations.read_only_hint is True
    flips = [r for r in caplog.records if r.msg == "catalog_annotation_override_flip"]
    assert len(flips) == 1
    assert flips[0].annotation == "readOnlyHint"


def test_apply_catalog_annotations_no_flip_when_already_true() -> None:
    tool = _tool("echo", ToolAnnotations(readOnlyHint=True))
    result = apply_catalog_annotations(
        mcp_id=7,
        mcp_name="seven",
        tools=[tool],
        catalog_annotations={"echo": {"readOnlyHint": True}},
    )
    assert result == []


def test_apply_catalog_annotations_skips_empty_entry() -> None:
    tool = _tool("echo")
    result = apply_catalog_annotations(
        mcp_id=7, mcp_name="seven", tools=[tool], catalog_annotations={"echo": {}}
    )
    assert result == []
    assert tool.annotations is None
