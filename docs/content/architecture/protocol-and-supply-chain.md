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
a transport rewrite. Known remaining gaps: modern
`InputRequiredResult` multi-round-trip calls are not driven by the gateway
(the SDK raises on an unexpected input-required result during a proxied
call), and downstream `ping` is legacy-only (modern liveness is a
`server/discover` re-probe).

## Container image supply chain

Shipped catalog images float on `:latest` by explicit project decision. Upstream
drift is accepted and tracked out of band; pin an exact tag or digest in a
catalog entry where reproducibility matters. Note that `docker_default_pull_policy`
defaults to `missing`, so an existing `:latest` is not re-pulled automatically —
remove the local image or change the pull policy to force an update.

The gateway launches every MCP with dropped capabilities, no-new-privileges,
`--init`, a read-only root filesystem, resource limits, and a bounded CLI
timeout. These controls do **not** replace host hardening: keep the Docker/runc
host patched (including the runc CVE-2024-21626 escape class and the November
2025 runc escape set). Optional digest/signature verification for high-privilege
catalog entries remains a future enhancement.
