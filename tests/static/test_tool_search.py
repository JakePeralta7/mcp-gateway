"""Unit tests for the gateway tool-search layer.

Pure FastMCP-based logic (no containers, no DB). The final tests guard the
FastMCP private API this module relies on and the tool-cache annotation gate.
"""

from __future__ import annotations

import inspect
import json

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
from mcp_gateway.proxy.tool_search import ToolSearcher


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


@pytest.mark.asyncio
async def test_bm25_search_returns_ranked_definitions() -> None:
    searcher = ToolSearcher(strategy="bm25", max_results=5)
    matched = await searcher.search(_tools(), "send an email")
    names = [t.name for t in matched]
    # Ranking order is a FastMCP internal; the contract is that the relevant
    # tool is among the matched definitions.
    assert "send_email" in names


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
    assert "No tools matched" in searcher.render([])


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


def test_fastmcp_server_surface_contract() -> None:
    """Guard the FastMCP surface main.py/thumb_search rely on (see main.py:210).

    - A FastMCP instance exposes a writable ``_mcp_server`` attribute (the
      gateway swaps in its own low-level server).
    - ``http_app()`` accepts ``stateless_http`` and ``transport`` kwargs.
    - The search transforms' ``_search`` is a coroutine (awaited by
      ``ToolSearcher.search``).
    """

    from fastmcp import FastMCP

    server = FastMCP("contract-test")
    assert hasattr(server, "_mcp_server")
    sentinel = object()
    server._mcp_server = sentinel  # type: ignore[assignment]
    assert server._mcp_server is sentinel

    params = inspect.signature(server.http_app).parameters
    assert "stateless_http" in params
    assert "transport" in params

    for transform in (BM25SearchTransform(), RegexSearchTransform()):
        assert inspect.iscoroutinefunction(transform._search)


def test_cacheable_only_readonly_or_idempotent_annotations() -> None:
    """SDK 2 uses snake_case fields; catalog/wire keys stay camelCase.

    This is the positive _cacheable case behind the gateway tool cache: a
    tool is cacheable only when readOnlyHint or idempotentHint is set.
    """
    bare = types.Tool(name="bare", description="No annotations", input_schema={"type": "object"})
    assert Gatekeeper._cacheable(bare) is False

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
    # idempotentHint=True after the flip makes it cacheable.
    assert Gatekeeper._cacheable(tool) is True

    neither = types.Tool(
        name="mutate",
        description="Neither hint set",
        input_schema={"type": "object"},
        annotations=types.ToolAnnotations(readOnlyHint=False, idempotentHint=False),
    )
    assert Gatekeeper._cacheable(neither) is False