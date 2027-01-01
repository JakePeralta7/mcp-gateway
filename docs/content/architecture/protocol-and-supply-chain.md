---
title: "Protocol & supply chain"
section: "Architecture"
order: 7
---

# Protocol era and image supply chain

## MCP protocol era

The installed SDK pins `mcp` 2.3.0 / `fastmcp` 4.2.9 and advertises
`LATEST_PROTOCOL_VERSION = 2026-07-28`. Introspection confirms the newer result
shape is available (`InputRequiredResult` with `resultType`). The gateway dials
downstream MCPs with the SDK's `ClientSession` and serves agents through
FastMCP's Streamable HTTP transport, so it does not hard-code or downgrade the
protocol version.

Downstream connects probe the modern era first (`server/discover`, spec
`2026-07-28`) and fall back to the legacy `initialize` handshake
(`<=2025-11-25`) on the same SDK session — see
[Connections](connections.md#protocol-eras-downstream-negotiation).
Introspection of the installed SDK confirmed full client-side modern
support (`ClientSession.discover()` with `-32022` retry,
`LATEST_MODERN_VERSION = 2026-07-28`, per-request `_meta`/header stamping
after adoption), and a raw-JSON-RPC probe confirmed the agent-facing
FastMCP `http_app` with the swapped low-level server already answers
`server/discover` and modern-stamped `tools/list`, so neither side needed
a transport rewrite. The agent-edge `tools/list` additionally sorts by
namespaced name, paginates with signed opaque cursors (100/page,
`-32602` on an invalid cursor), and passes modern `ttlMs`/`cacheScope`
cache hints through (aggregated, always `private` for the per-agent
filtered catalog) — see [Tool exposure](tool-exposure.md#toolslist-ordering-pagination-and-cache-hints). The gateway also emits per-session `tools/list_changed` notifications
when an individual session's visible set changes — see
[list_changed semantics](tool-exposure.md#toolslist_changed-notifications).
Known remaining gaps: modern
`InputRequiredResult` multi-round-trip calls are not driven by the gateway
(the SDK raises on an unexpected input-required result during a proxied
call), and downstream `ping` is legacy-only (modern liveness is a
`server/discover` re-probe).

### FastMCP/mcp private-API reliances

The `<5` / `<3` version caps in `pyproject.toml` exist because the
gateway leans on a small inventory of private or thinly-documented SDK
surfaces. Each one is pinned by a behavioural contract test that fails
loudly on a bump (`tests/static/test_fastmcp_contract.py`, plus surface
checks in `tests/static/test_tool_search.py`):

| Reliance | Site | Contract |
|---|---|---|
| `FastMCP._mcp_server` swap | `app_factory.build_mcp_starlette_app` | swapped server actually serves `tools/list` over ASGI |
| `FastMCP.http_app(path=, transport=, stateless_http=)` kwargs | `app_factory` | call succeeds and mounts the route; sessionful mode assigns session ids; a foreign/unknown session id gets 404 and a fresh initialize then works; modern sessionless requests are served without a session |
| Search transforms' `_search` (`BM25SearchTransform`, `RegexSearchTransform`) | `proxy/tool_search.py` | private coroutine yields the matching tool for both strategies |
| `FastMCPTool(...)` whitelist + `to_mcp_tool` / search serializers | `proxy/tool_search.py` (`_to_fastmcp`) | title/inputSchema/outputSchema/annotations/icons/execution/`_meta` (incl. `gatewayCacheHints`) round-trip |
| `ServerSession.send_tool_list_changed` + `ctx.session._connection.session_id` | `proxy/list_changed.py`, `proxy/gateway_server.py` | typed helper routes to the standalone outbound; connection key stable per session |
| `Server.create_initialization_options` capability derivation + `on_subscriptions_listen` | `proxy/gateway_server.py` | `tools.listChanged` declared in legacy and modern eras |
| `ClientSession(message_handler=...)` notification tee | `mcps/connection.py` | constructor kwarg present; validated `ToolListChangedNotification` delivered |
| `ListenHandler(bus)` subscription protocol | `proxy/list_changed.py` | ack-first, per-principal filtered delivery on the listen stream |

Adjacent non-SDK privates (`httpcore._backends` in `proxy/webhook.py`,
httpx internals in `security/http_response_limit.py`) are outside this
inventory but worth re-checking on any httpx bump.

## Container image supply chain

Every shipped catalog image is a tag-only reference with an explicit tag
(`repo:tag`, no `@sha256` digest pin), enforced by
`tests/static/test_catalog_hardening.py`. `clickhouse` and `github` pin
version tags; latest-track entries stay `:latest`. Because catalog images
are tag-only, the **Pull image** action (which forces
`pull_policy=always`) pulls the movable tag fresh. Note that
`docker_default_pull_policy` defaults to `missing`, so an existing image is
not re-pulled on every launch automatically — use **Pull image**, remove the
local image, or change the pull policy to force an update.

The gateway launches every MCP with dropped capabilities, no-new-privileges,
`--init`, a read-only root filesystem, resource limits, and a bounded CLI
timeout. These controls do **not** replace host hardening: keep the Docker/runc
host patched (including the runc CVE-2024-21626 escape class and the November
2025 runc escape set). Optional signature verification for catalog entries
remains a future enhancement.
