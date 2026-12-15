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
filtered catalog) — see [Tool exposure](tool-exposure.md#toolslist-ordering-pagination-and-cache-hints). Known remaining gaps: modern
`InputRequiredResult` multi-round-trip calls are not driven by the gateway
(the SDK raises on an unexpected input-required result during a proxied
call), and downstream `ping` is legacy-only (modern liveness is a
`server/discover` re-probe).

## Container image supply chain

Every shipped catalog image is digest-pinned (`repo:tag@sha256:...`),
enforced by `tests/static/test_catalog_hardening.py`; a floating `:latest`
tag is allowed only via that test's explicit allowlist. Note that
`docker_default_pull_policy` defaults to `missing`, so an existing image is
not re-pulled automatically — remove the local image or change the pull
policy to force an update.

The gateway launches every MCP with dropped capabilities, no-new-privileges,
`--init`, a read-only root filesystem, resource limits, and a bounded CLI
timeout. These controls do **not** replace host hardening: keep the Docker/runc
host patched (including the runc CVE-2024-21626 escape class and the November
2025 runc escape set). Optional signature verification for catalog entries
remains a future enhancement.
