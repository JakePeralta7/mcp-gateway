---
title: "Tool exposure"
section: "Architecture"
order: 6
---

# Tool exposure

How downstream tools are presented to agents.

## Namespacing

Every tool is exposed with a namespaced name:

```
{workspace_slug}__{mcp_slug}__{tool_name}
```

Example: `prod__fetch__fetch_url`

The namespace comes from:
- Workspace slug (configured when creating the workspace)
- MCP slug (the catalog `key`, e.g., `fetch`)
- Tool name (from the MCP's `tools/list`)

This prevents collisions when multiple workspaces or MCPs expose tools with the
same name.

Downstream tool names are validated at connect (charset `[A-Za-z0-9._-]`,
1–128 chars, and the namespaced name must fit 128 chars). A tool whose name
cannot be namespaced safely is skipped — logged and absent from `tools/list`
— while the MCP's other tools are unaffected. On every (re)connect the
gateway also hashes each tool's definition (name, description, input schema,
annotations) against the previous connect; a change records a
`tool_definitions_changed` connection event so a silent upstream definition
swap ("rug-pull") is visible in the MCP's event feed.

## Exposure modes

| Mode | `tools/list` returns | Use case |
|------|---------------------|----------|
| `full` (default) | Every granted namespaced tool (100 per page; follow `nextCursor` — see [ordering, pagination, and cache hints](#toolslist-ordering-pagination-and-cache-hints)) | Small catalogs, full context |
| `search` | `gateway__search_tools` and `gateway__call_tool` only | Large catalogs, keep context small |

Set globally with `tool_exposure_mode` or per-agent via
`Agent.tool_exposure_mode`.

### Search mode

In search mode:
1. Agent sees only two synthetic tools: `gateway__search_tools` and `gateway__call_tool`
2. Real tools stay callable — they're discovered on demand
3. Call `gateway__search_tools` with a query → get ranked matches
4. Call `gateway__call_tool` with the exact namespaced tool name

Ranking reuses FastMCP's private search primitives (BM25), so `fastmcp` is
pinned `>=4.2.4,<5`.

### Per-agent override

```python
# In agent create/update
{
    "tool_exposure_mode": "search"  # or "full"
}
```

## tools/list ordering, pagination, and cache hints

The agent-facing `tools/list` wire shape (MCP spec sections below):

### Ordering guarantee

Tools are returned sorted by their namespaced tool name, ascending, in
both exposure modes. Handle iteration order and downstream listing order
never leak onto the wire: the same tool set always produces the same
list, which keeps client and prompt caches stable.

### Pagination

- Page size is server-chosen: **100 tools per page**. A catalog that fits
  one page returns exactly as before (no `nextCursor`); larger catalogs
  return a `nextCursor` and clients walk pages until it is absent.
- Cursors are opaque: treat them as bearer position tokens, do not parse
  or persist them across sessions. Each cursor is HMAC-signed and bound
  to a fingerprint of the exact sorted catalog it was minted from.
- An invalid, forged, or foreign cursor — including one minted for a
  catalog that has since changed — fails with JSON-RPC error **-32602**
  (`invalid cursor`), never a silent full list. On that error, discard
  any pages already fetched and re-fetch from the beginning without a
  cursor. There is no cross-page snapshot guarantee beyond that: if the
  catalog changes mid-walk you get the coded error above, not a torn
  listing.
- Pagination applies to every `tools/list` response, including search
  mode (pinned + synthetic tools). Search *results* (`gateway__search_tools`
  calls) are not paginated; they keep their ranked, capped shape.

### Cache hints (ttlMs / cacheScope)

In protocol revision 2026-07-28 these are fields of the `tools/list`
**result**, not of individual tools. The gateway aggregates the hints
its downstream MCPs declared on their own list results:

- `ttlMs` is the minimum over contributing MCPs (0 = immediately stale
  when none declared a hint, e.g. legacy-era downstreams).
- `cacheScope` is always `private`: the gateway's list is filtered per
  agent, so a cached copy must never be served to a different
  authorization context — even when every downstream said `public`.
- Each namespaced tool also carries its source MCP's hints under
  `_meta.gatewayCacheHints`, so search-rendered definitions show the
  same freshness signal. The synthetic `gateway__search_tools` /
  `gateway__call_tool` tools declare no per-tool hints (no such Tool
  fields exist in the spec); their freshness is the catalog's, expressed
  once on the result in search mode.

### Version gating

| Negotiated version | `nextCursor` | Result `ttlMs`/`cacheScope` | `_meta.gatewayCacheHints` (list + search render) |
|---|---|---|---|
| 2026-07-28 (modern) | yes | yes | yes |
| 2025-11-25 and earlier (legacy) | yes | stripped | stripped |
| Unknown / missing | yes | stripped | stripped |

"Unknown" is conservative on purpose: unrecognized versions get the
pre-2026 shape. Modern/legacy here are the installed SDK's constants
(`mcp.types.version`: `LATEST_MODERN_VERSION`, `MODERN_PROTOCOL_VERSIONS`,
`HANDSHAKE_PROTOCOL_VERSIONS`).

Spec references: Pagination and Caching utilities, and Tools (Listing
Tools), at
<https://modelcontextprotocol.io/specification/2026-07-28/server/tools>
and <https://modelcontextprotocol.io/specification/2026-07-28/server/utilities/pagination>;
the 2025-11-25 revision has the same pagination contract without the
caching fields.
## Tool cache

Results for tools carrying `readOnlyHint` are cached (TTL, bounded).
`idempotentHint` alone never enables caching: idempotent means safe to
retry, not read-only (an idempotent DELETE is still destructive). The
gateway serves deep copies so cached objects can't be mutated by callers.

| Setting | Default |
|---------|---------|
| `tool_cache_ttl_seconds` | 3600 |
| `tool_cache_max_entries` | 10000 |

Set TTL to `0` to disable caching.

Only tools annotated `readOnlyHint` are cached (see
[annotations](#tool-annotations-in-catalog)).

### Cache control

```bash
# Stats
GET /api/admin/cache?workspace_id=1

# Flush workspace cache
DELETE /api/admin/cache?workspace_id=1
```

## Tool annotations in catalog

Catalog entries can declare default annotations per MCP. Set `tool_annotations`
on the entry via `PUT /api/admin/mcp-catalog/{key}`:

```json
{
  "default": { "readOnlyHint": true },
  "write_tool": { "readOnlyHint": false, "idempotentHint": true }
}
```

Shipped presets use the same shape in YAML. Catalog values overlay the
annotations the MCP server emits. If an overlay flips an explicit downstream
`false` to `true` (e.g. a tool declared writable suddenly reads read-only),
the gateway logs a warning and records an `annotation_override` connection
event instead of flipping silently.

## See also

- [Architecture overview](index.md)
- [Connections](connections.md)
- [MCP catalog](../mcp-catalog/index.md) — how to manage `tool_annotations`