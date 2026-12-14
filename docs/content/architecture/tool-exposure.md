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
| `full` (default) | Every granted namespaced tool | Small catalogs, full context |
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