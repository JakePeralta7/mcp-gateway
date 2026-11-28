"""Unit tests for the gateway tool-search layer.

Pure FastMCP-based logic (no containers); only the shared DB fixture runs.
The final test guards the FastMCP private API this module relies on.
"""

from __future__ import annotations

import inspect
import json
from importlib.metadata import version

import mcp.types as types
import pytest
from fastmcp.server.transforms.search import (
    BM25SearchTransform,
    RegexSearchTransform,
    serialize_tools_for_output_json,
    serialize_tools_for_output_markdown,
)
from fastmcp.server.transforms.search.base import _extract_searchable_text
from fastmcp.server.transforms.search.bm25 import _BM25Index, _catalog_hash
from fastmcp.tools.base import Tool as FastMCPTool

from mcp_gateway.mcps.tool_annotations import annotation_value, apply_annotations
from mcp_gateway.proxy.gatekeeper import Gatekeeper
from mcp_gateway.proxy.tool_search import (
    GATEWAY_CALL_TOOL,
    GATEWAY_SEARCH_TOOL,
    ToolSearcher,
    synthetic_tools,
)


def _tools() -> list[types.Tool]:
    return [
        types.Tool(
            name="send_email",
            description="Send an email message to a recipient",
            input_schema={
                "type": "object",
                "properties": {"to": {"type": "string", "description": "Email address"}}
            },
        ),
        types.Tool(
            name="search_database",
            description="Search database records by keyword",
            input_schema={
                "type": "object",
                "properties": {"query": {"type": "string"}}
            },
        ),
        types.Tool(
            name="delete_record",
            description="Delete a record from the database",
            input_schema={
                "type": "object",
                "properties": {"id": {"type": "integer"}}
            },
        ),
    ]


def test_synthetic_tools_shape() -> None:
    tools = synthetic_tools()
    names = [t.name for t in tools]
    assert names == [GATEWAY_SEARCH_TOOL, GATEWAY_CALL_TOOL]
    assert all("properties" in (t.input_schema or {}) for t in tools)


@pytest.mark.asyncio
async def test_bm25_search_returns_ranked_definitions() -> None:
    searcher = ToolSearcher(strategy="bm25", max_results=5)
    matched = await searcher.search(_tools(), "send an email")
    names = [t.name for t in matched]
    assert "send_email" in names
    assert names[0] == "send_email"


@pytest.mark.asyncio
async def test_regex_search_returns_matching_definitions() -> None:
    searcher = ToolSearcher(strategy="regex", max_results=5)
    matched = await searcher.search(_tools(), "database")
    names = [t.name for t in matched]
    assert "search_database" in names
    assert "delete_record" in names
    assert "send_email" not in names


@pytest.mark.asyncio
async def test_search_respects_max_results() -> None:
    searcher = ToolSearcher(strategy="regex", max_results=1)
    matched = await searcher.search(_tools(), "database")
    assert len(matched) == 1


@pytest.mark.asyncio
async def test_search_empty_and_blank_queries() -> None:
    searcher = ToolSearcher(strategy="bm25")
    assert await searcher.search([], "anything") == []
    assert await searcher.search(_tools(), "") == []
    assert await searcher.search(_tools(), "   ") == []


def test_render_json_is_list_tools_shape() -> None:
    searcher = ToolSearcher(result_format="json")
    payload = json.loads(searcher.render(_tools()))
    assert isinstance(payload, list)
    entry = payload[0]
    assert {"name", "description", "inputSchema"} <= set(entry)
    assert "meta" not in entry


def test_render_markdown_and_empty() -> None:
    searcher = ToolSearcher(result_format="markdown")
    text = searcher.render(_tools())
    assert "### send_email" in text
    assert "No tools matched the query." == searcher.render([])


def test_fastmcp_version_floor() -> None:
    """4.2.4 is the first supported v4 release for the private search API."""
    installed = tuple(int(part) for part in version("fastmcp").split(".")[:3])
    assert (4, 2, 4) <= installed < (5, 0, 0)


def test_fastmcp_private_api_contract() -> None:
    """Fail loudly if the pinned FastMCP internals move (pyproject: fastmcp>=4.2.4,<5)."""

    def _check(name: str, call):
        assert call is not None, f"fastmcp private symbol {name!r} is gone"

    _check("_extract_searchable_text", _extract_searchable_text)
    _check("_BM25Index", _BM25Index)
    _check("_catalog_hash", _catalog_hash)
    _check("serialize_tools_for_output_json", serialize_tools_for_output_json)
    _check("serialize_tools_for_output_markdown", serialize_tools_for_output_markdown)
    for transform in (BM25SearchTransform(), RegexSearchTransform()):
        _check(f"{type(transform).__name__}._search", transform._search)
        params = inspect.signature(transform._search).parameters
        assert list(params) == ["tools", "query"]

    ft = FastMCPTool(name="t", description="d", parameters={"type": "object"})
    assert isinstance(_extract_searchable_text(ft), str)
    idx = _BM25Index()
    idx.build(["t d"])
    assert isinstance(idx.query("d", 5), list)


def test_tool_annotation_aliases_are_mutable_and_readable() -> None:
    """SDK 2 uses snake_case fields; catalog/wire keys stay camelCase."""
    annotations = types.ToolAnnotations(readOnlyHint=True, idempotentHint=False)

    apply_annotations(annotations, {"readOnlyHint": False, "idempotentHint": True})

    assert annotations.read_only_hint is False
    assert annotations.idempotent_hint is True
    assert annotation_value(annotations, "readOnlyHint") is False
    assert annotation_value(annotations, "idempotentHint") is True

    tool = types.Tool(
        name="fetch",
        description="Read-only fetch",
        input_schema={"type": "object"},
        annotations=annotations,
    )
    assert Gatekeeper._cacheable(tool) is True