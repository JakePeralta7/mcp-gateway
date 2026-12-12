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

No session/discovery protocol rewrite was made as part of the lifecycle audit:
the deployed SDK already negotiates the current revision, and unverified spec
text was not treated as a requirement. Revisit only when bumping the SDK or
when an MCP actually requires a newer optional capability.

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
