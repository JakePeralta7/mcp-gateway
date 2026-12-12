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


def _annotated_tool(name: str, **hints: bool | None) -> types.Tool:
    return types.Tool(
        name=name,
        description=name,
        input_schema={"type": "object"},
        annotations=types.ToolAnnotations(**hints),  # type: ignore[arg-type]
    )


def test_cacheable_only_readonly_hint() -> None:
    """Cacheable iff readOnlyHint is True — idempotentHint alone never caches.

    SDK 2 uses snake_case fields; catalog/wire keys stay camelCase (the
    apply_annotations round-trip below guards that mapping).
    """
    # No annotations at all.
    bare = types.Tool(name="bare", description="No annotations", input_schema={"type": "object"})
    assert Gatekeeper._cacheable(bare) is False

    # The one positive case.
    assert Gatekeeper._cacheable(_annotated_tool("fetch", readOnlyHint=True)) is True

    # idempotentHint-only: idempotent != read-only (an idempotent DELETE is
    # still destructive), so this must NOT be cached.
    assert Gatekeeper._cacheable(_annotated_tool("delete", idempotentHint=True)) is False

    # readOnlyHint explicitly False with idempotentHint True (post-flip state
    # exercised through apply_annotations below).
    annotations = types.ToolAnnotations(readOnlyHint=True, idempotentHint=False)
    apply_annotations(annotations, {"readOnlyHint": False, "idempotentHint": True})

    assert annotations.read_only_hint is False
    assert annotations.idempotent_hint is True
    assert annotation_value(annotations, "readOnlyHint") is False
    assert annotation_value(annotations, "idempotentHint") is True

    flipped = types.Tool(
        name="fetch",
        description="Read-only fetch",
        input_schema={"type": "object"},
        annotations=annotations,
    )
    assert Gatekeeper._cacheable(flipped) is False

    # Neither hint.
    assert (
        Gatekeeper._cacheable(
            _annotated_tool("mutate", readOnlyHint=False, idempotentHint=False)
        )
        is False
    )

    # Destructive edge: destructiveHint=True never enables caching on its
    # own, and readOnlyHint=False keeps it uncacheable even when idempotent.
    assert (
        Gatekeeper._cacheable(
            _annotated_tool("destroy", destructiveHint=True, idempotentHint=True)
        )
        is False
    )
    # Contradictory annotations (readOnly + destructive): the readOnly-only
    # ruling caches on readOnlyHint alone; document that choice here so a
    # future policy change has to update this case deliberately.
    assert (
        Gatekeeper._cacheable(
            _annotated_tool("contradictory", readOnlyHint=True, destructiveHint=True)
        )
        is True
    )


def test_namespaced_tool_preserves_full_definition() -> None:
    """_visible_tools copies via model_copy: nothing downstream declared is lost."""
    original = types.Tool(
        name="fetch_url",
        title="Fetch a URL",
        description="Fetch",
        input_schema={"type": "object"},
        output_schema={"type": "object", "properties": {"ok": {"type": "boolean"}}},
        icons=[types.Icon(src="https://example.invalid/icon.png", mimeType="image/png")],
        execution=types.ToolExecution(taskSupport="optional"),
        annotations=types.ToolAnnotations(readOnlyHint=True),
        meta={"vendor": "acme"},
    )

    namespaced = Gatekeeper._namespaced_tool("prod", "fetch", original)

    assert namespaced.name == "prod__fetch__fetch_url"
    assert namespaced.title == "Fetch a URL"
    assert namespaced.icons == original.icons
    assert namespaced.execution == original.execution
    assert namespaced.meta == {"vendor": "acme"}
    assert namespaced.output_schema == original.output_schema
    assert namespaced.annotations is not None
    assert namespaced.annotations.read_only_hint is True
    # model_copy must not mutate the downstream original held by the manager.
    assert original.name == "fetch_url"


def test_render_preserves_annotations_output_schema_and_title() -> None:
    """Search render carries the full definition, not a name/description shell."""
    tool = types.Tool(
        name="prod__fetch__fetch_url",
        title="Fetch a URL",
        description="Fetch a URL and return markdown",
        input_schema={
            "type": "object",
            "properties": {"url": {"type": "string"}},
            "required": ["url"],
        },
        output_schema={"type": "object", "properties": {"markdown": {"type": "string"}}},
        annotations=types.ToolAnnotations(readOnlyHint=True, destructiveHint=False),
        icons=[types.Icon(src="https://example.invalid/icon.png")],
        meta={"vendor": "acme"},
    )

    searcher = ToolSearcher(result_format="json")
    payload = json.loads(searcher.render([tool]))
    [entry] = payload
    assert entry["title"] == "Fetch a URL"
    assert entry["annotations"] == {"readOnlyHint": True, "destructiveHint": False}
    assert entry["outputSchema"] == {
        "type": "object",
        "properties": {"markdown": {"type": "string"}},
    }
    assert entry["icons"][0]["src"] == "https://example.invalid/icon.png"
    # The tool's own _meta survives; FastMCP's injected tags do not.
    assert entry["_meta"] == {"vendor": "acme"}
    # Rendering must not mutate the source tool's meta.
    assert tool.meta == {"vendor": "acme"}

    markdown = ToolSearcher(result_format="markdown").render([tool])
    assert "Returns" in markdown
    assert "markdown" in markdown