"""Dynamic tool search (search-then-call) for large tool catalogs.

When an agent is in ``search`` exposure mode, the gateway advertises only two
synthetic tools instead of the full, namespaced catalog:

* ``gateway__search_tools`` -- find tools matching a query and return their full
  definitions (in the same JSON shape as ``tools/list``).
* ``gateway__call_tool``    -- execute a tool discovered via search, by name.

The original tools are hidden from the listing but remain fully callable,
directly or through the call-tool proxy. Ranking and serialization reuse
FastMCP's search primitives (``_search`` / ``_BM25Index`` /
``_extract_searchable_text`` / ``serialize_tools_for_output_*``) so the gateway
stays behaviourally consistent with FastMCP servers. This couples us to
FastMCP internals; ``pyproject.toml`` pins ``fastmcp>=4.2.4,<5`` and
``tests/static/test_tool_search.py`` guards the private API (the search-mode
endpoint behaviour is covered by ``tests/e2e/test_mcp_endpoint.py``).
"""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence

import mcp.types as types
from fastmcp.server.transforms.search import (
    BM25SearchTransform,
    RegexSearchTransform,
    serialize_tools_for_output_json,
    serialize_tools_for_output_markdown,
)
from fastmcp.tools.base import Tool as FastMCPTool

from mcp_gateway.proxy.tools_list import CACHE_HINTS_META_KEY, supports_cache_hints

logger = logging.getLogger(__name__)

GATEWAY_SEARCH_TOOL = "gateway__search_tools"
GATEWAY_CALL_TOOL = "gateway__call_tool"
GATEWAY_TOOL_NAMES = frozenset({GATEWAY_SEARCH_TOOL, GATEWAY_CALL_TOOL})

_EMPTY_RESULT = "No tools matched the query."


def synthetic_tools() -> list[types.Tool]:
    """The two meta-tools advertised in place of the catalog in search mode."""
    return [
        types.Tool(
            name=GATEWAY_SEARCH_TOOL,
            description=(
                "Search the available tools by keyword or natural-language query "
                "and return the full definitions of the matching tools. Call a "
                f"returned tool by its exact name, directly or via {GATEWAY_CALL_TOOL}."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Keywords describing the capability you need.",
                    }
                },
                "required": ["query"],
            },
        ),
        types.Tool(
            name=GATEWAY_CALL_TOOL,
            description=(
                "Execute a tool previously discovered via "
                f"{GATEWAY_SEARCH_TOOL}, by its exact name."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Exact tool name."},
                    "arguments": {
                        "type": "object",
                        "description": "Arguments to pass to the tool.",
                        "additionalProperties": True,
                    },
                },
                "required": ["name"],
            },
        ),
    ]


def _to_fastmcp(tool: types.Tool) -> FastMCPTool:
    # Carry the full definition across so search ranking and rendering see
    # the same tool agents would get from tools/list. FastMCP's serializer
    # emits title/icons/execution/outputSchema/annotations/_meta from these
    # fields (verified against fastmcp 4.2.x ``to_mcp_tool``); without them
    # the rendered definitions silently drop annotations and outputSchema.
    # Neither the SDK ``Tool`` nor FastMCP's ``Tool`` has ttlMs/cacheScope
    # fields (they are tools/list *result*-level in 2026-07-28), so the
    # per-tool carriage seam is ``meta``: the gateway stamps each
    # namespaced tool's source hints under ``_meta[gatewayCacheHints]``
    # and the copy below carries them into the rendered definitions.
    return FastMCPTool(
        name=tool.name,
        title=tool.title,
        description=tool.description,
        parameters=tool.input_schema,
        output_schema=tool.output_schema,
        annotations=tool.annotations,
        icons=tool.icons,
        execution=tool.execution,
        meta=dict(tool.meta) if tool.meta else None,
    )


class ToolSearcher:
    """Rank a namespaced tool catalog and render matched definitions."""

    def __init__(
        self,
        *,
        strategy: str = "bm25",
        max_results: int = 5,
        result_format: str = "json",
    ) -> None:
        self.strategy = strategy if strategy in {"bm25", "regex"} else "bm25"
        self.max_results = max(1, max_results)
        self.result_format = result_format if result_format in {"json", "markdown"} else "json"
        self._transform = (
            BM25SearchTransform(max_results=self.max_results)
            if self.strategy == "bm25"
            else RegexSearchTransform(max_results=self.max_results)
        )

    async def search(self, tools: Sequence[types.Tool], query: str) -> list[types.Tool]:
        """Return the tools matching ``query``, best-ranked first (max_results)."""
        query = (query or "").strip()
        if not query or not tools:
            return []
        fast = [_to_fastmcp(t) for t in tools]
        matched = await self._transform._search(fast, query)
        by_name = {t.name: t for t in tools}
        return [by_name[m.name] for m in matched if m.name in by_name]

    def render(self, tools: Sequence[types.Tool], *, protocol_version: str | None = None) -> str:
        """Render matched tools in the configured output format.

        ``protocol_version`` gates the per-tool cache hints: only modern
        (2026-07-28+) negotiated versions keep ``gatewayCacheHints`` in
        the rendered ``_meta``; legacy/unknown get the pre-T27a shape.
        Search results are tool-call text, so no SDK per-version sieve
        applies here -- the gateway must strip them itself.
        """
        if not tools:
            return _EMPTY_RESULT
        fast = [_to_fastmcp(t) for t in tools]
        if self.result_format == "markdown":
            return serialize_tools_for_output_markdown(fast)
        payload = serialize_tools_for_output_json(fast)
        for item in payload:
            # FastMCP attaches {"fastmcp": {"tags": []}} under "_meta"; strip
            # only that injected key so the tool's own _meta survives, and
            # drop the _meta entry entirely when nothing of the tool's own
            # remains (keeps the result lean).
            meta = item.get("_meta")
            if isinstance(meta, dict):
                meta.pop("fastmcp", None)
                if not supports_cache_hints(protocol_version):
                    meta.pop(CACHE_HINTS_META_KEY, None)
                if not meta:
                    item.pop("_meta", None)
            item.pop("meta", None)
        return json.dumps(payload, indent=2)
