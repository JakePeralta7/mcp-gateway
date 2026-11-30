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

Results for tools carrying `readOnlyHint` or `idempotentHint` are cached
(TTL, bounded). The gateway serves deep copies so cached objects can't be
mutated by callers.

| Setting | Default |
|---------|---------|
| `tool_cache_ttl_seconds` | 3600 |
| `tool_cache_max_entries` | 10000 |

Set TTL to `0` to disable caching.

Only tools annotated `readOnlyHint` or `idempotentHint` are cached (see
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

Shipped presets use the same shape in YAML. If an MCP server emits its own
annotations, they take precedence over catalog defaults.

## See also

- [Architecture overview](index.md)
- [Connections](connections.md)
- [MCP catalog](../mcp-catalog/index.md) — how to manage `tool_annotations`