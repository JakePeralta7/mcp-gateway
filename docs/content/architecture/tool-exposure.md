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

### `tools/list_changed` notifications

The gateway emits `notifications/tools/list_changed` to a connected
client session when **that session's own visible tool set** changes:
tools are added, removed, or renamed for its agent (including the
catalog promote/rollback and MCP reconnect paths, downstream
`list_changed` refreshes, lease loss, and grant changes that alter
visibility). Detection is a single seam in the manager/listing path:
after any lease-owned handle's tool set settles (connect finalisation,
downstream refresh, disconnect) **and at the end of every reconcile**
— `tick()` always ends by reconciling, and that tail fire is the only
seam that sees events with no handle churn (lease loss leaves the local
handle untouched; grant-only edits touch no handle at all). Each
registered session's RBAC-filtered visible set is recomputed through
the same gatekeeper path as `tools/list` and diffed against the set
that session last listed. Lease-loss and grant-only changes therefore
notify at the next tick at the latest (bound: one tick interval,
5 s by default, plus the coalesce window); grant mutations invalidate
the RBAC cache immediately, so the tick diff is never working from
stale grants.

Semantics worth knowing:

- **Per-session, never broadcast.** A change to tools an agent cannot
  call produces no notification for its sessions — no spurious
  refetches, and no timing leak about other agents' catalogs. A session
  that refetches on its own inside the coalesce window rebaselines and
  suppresses the pending notification.
- **Coalescing.** Changes detected within 250 ms collapse to one
  notification per session; a burst of reconnects on one reconcile tick
  yields a single refetch, not one per MCP. A change landing while a
  check is already recomputing or sending schedules one follow-up
  check, so a burst longer than the window always ends with the final
  state delivered — never an intermediate notification with the last
  change lost.
- **Search mode.** The visible set is pinned tools plus the two
  synthetics, so churn among hidden (non-pinned) tools does not notify —
  search results are computed fresh per call anyway. Definition-only
  changes (same names, edited schema) do not notify either; the diff is
  over names, matching the pagination cursor fingerprint.
- **Downstream forwarding.** When a downstream MCP sends
  `notifications/tools/list_changed`, the gateway re-lists that MCP
  through the normal connect finalisation path (invalid-name filtering,
  catalog annotations, definition-change tripwire) and the per-session
  diff above decides who is notified. Resource list changes are
  forwarded the same way (the gateway serves namespaced
  resources/templates lists with per-session resources/list_changed).
  Prompt list changes are forwarded the same way (the gateway serves
  namespaced prompts/list + prompts/get with per-session
  prompts/list_changed; embedded/linked URIs in prompt results must
  pass the prompt owner's resource visibility rule and are rewritten
  to namespaced URIs, else the whole get is rejected). Downstream,
  legacy prompt list-changed notifications ride the connection tee
  into a primitives recapture; modern (2026-07-28) downstreams are
  watched by the per-handle subscriptions/listen driver, whose
  per-stream filter requests prompts_list_changed (and
  resources_list_changed) only when the downstream advertises the
  corresponding capability — a PromptsListChanged event schedules the
  same recapture, whose finalize fires the prompts hook. Residual
  bound: a modern downstream advertising neither resources nor
  prompts gets no listen stream (nothing to forward), and a
  downstream that refuses listen degrades to reconnect-only change
  detection, as for resources.
- **Delivery by era.** Legacy clients (<=2025-11-25) receive the
  notification on their session's standalone stream. Modern clients
  (2026-07-28) receive the same notification on a
  `subscriptions/listen` stream they opened — the SDK forbids bare
  change notifications outside a listen stream at that era — filtered
  to their own principal. The gateway declares `tools.listChanged`
  accordingly in both eras. A client that neither lists on the
  connection nor opens a listen stream gets no push; the next
  `tools/list` is always computed fresh.
- **Multi-replica scope.** Notifications are per-connection: only
  sessions attached to a replica are notified by it, and only for
  MCPs whose lease that replica owns (consistent with the lease-gated
  serving path). There is no cross-replica broadcast; a session pinned
  to another replica is notified by that replica when its handles
  change.
- **Transport.** Agent-facing HTTP is sessionful
  (`stateless_http=False`): in the SDK's stateless mode each request
  gets a throwaway connection whose outbound channel drops
  server-initiated notifications by construction. Consequences for
  legacy-handshake clients (<=2025-11-25):
  - They must `initialize` first and replay their `Mcp-Session-Id` on
    every request (SDK clients do this automatically). Raw clients
    that POSTed `tools/list` with no initialize under the old
    stateless mode now get `400 Missing session ID`.
  - Sessions are replica-local in-memory state, so the load balancer
    **must** route stickily by agent GUID for these clients (see
    [routing](..\u002foperations/index.md#routing-and-mcp-runtime-ownership));
    without affinity every cross-replica request 404s.
  - A replica restart (or crash) loses all its sessions. A session id
    the transport does not know — foreign replica or post-restart —
    gets `404 Session not found`, after which a fresh `initialize`
    works end to end (pinned by ASGI contract tests in
    `tests/static/test_fastmcp_contract.py`). Whether a given client
    library automatically re-initializes on that 404 instead of
    hard-failing is client behaviour the gateway cannot verify here —
    it is a deploy-smoke check per client in use.
  - Modern-era clients (2026-07-28) are exempt from all of the above:
    single-exchange requests carry their version in the envelope,
    dispatch with no session and no initialize, and need no affinity
    (verified sessionless `tools/list` returns 200 with no session id).

On receipt, clients should discard any pagination cursor and refetch
from page one — outstanding cursors already fail closed with `-32602`
after a catalog change, so a notification plus a mid-walk cursor error
both resolve the same way: restart the walk.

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

## Admin tool inventory

`GET /api/admin/mcps/{id}/tools` is the admin inventory of one MCP, not an
exposure path: it lists every tool the MCP reports (bounded descriptions and
optional bounded input schemas, page-limited) regardless of agent grants. An
agent's `tools/list` preview is different by design: it is filtered by that
agent's policy and tool-class grants and returns only namespaced, callable
tools. Use the inventory to inspect what an MCP offers; use the agent preview
to see what an agent can actually call.

## See also

- [Architecture overview](index.md)
- [Connections](connections.md)
- [MCP catalog](../mcp-catalog/index.md) — how to manage `tool_annotations`