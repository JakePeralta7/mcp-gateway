# PROG-02: mcp-gateway admin MCP server

- **Status:** Accepted
- **Date:** 2026-12-20
- **Scope:** mcp-gateway
- **Ecosystem decision:** hub ADR 0022
  (`docs/decisions/0022-api-token-client-mcp-program.md` in the ecosystem hub)
  defines the shared program contract; this record records the
  mcp-gateway-specific choices.
- **Task:** EAB-80 (wave 5)
- **Builds on:** PROG-01 (API access, EAB-78) and `clients/python` (EAB-79)

## Context

ADR 0022 requires each app to ship a standalone stdio MCP server wrapping its
Python client, with read-only defaults, annotated tools, a registration and
client-seam read-only guard, coded errors, redaction and golden snapshots.
mcp-gateway already serves an agent data-plane MCP endpoint
(`/mcp/{agent_guid}`, authenticated by `mcpk_` keys); that endpoint is not
an admin surface and must not become one. The public admin contract
(`contracts/openapi-v1.json`, 57 operations) and the `mcp-gateway-client` package
exist from EAB-78/EAB-79.

## Decisions

1. **Topology.** `mcp/gateway-admin-mcp` is a separate external stdio server.
   Admin tools are never added to `/mcp/{agent_guid}`. There is no gateway
   catalog entry: a cataloged admin MCP would let an agent reconfigure the
   gateway (a control-plane loop), so catalog exposure is a separate,
   explicit, high-privilege operator decision. D13's "external stdio first"
   is implemented; the catalog option is deliberately not taken.
2. **Names.** Distribution `mcp-gateway-admin-mcp`, import
   `gateway_admin_mcp`, console `gateway-admin-mcp`, Python `>=3.14`.
   Independent uv project over `clients/python` by path source until the
   client is published (no publish here).
3. **Settings are environment-only.** `MCP_GATEWAY_URL`,
   `MCP_GATEWAY_API_TOKEN` (`SecretStr`), `MCP_GATEWAY_TIMEOUT`,
   `MCP_GATEWAY_READ_ONLY` (default true),
   `MCP_GATEWAY_TOKEN_WRITE_SCOPE` (default false),
   `MCP_GATEWAY_MAX_ROWS`, plus the client's explicit
   `MCP_GATEWAY_ALLOW_INSECURE_HTTP`/`MCP_GATEWAY_ALLOW_PRIVATE_NETWORK`
   opt-ins. The server never imports the app or reads database/bootstrap
   configuration.
4. **Allowlist.** Every tool maps to exactly one public operation.
   All public operations are exposed except `deleteAdminCache` (a
   gateway-wide operational action, not a resource mutation; cache statistics
   stay readable). Writes are limited to the mutations the public contract
   exposes: policies, workspaces and workspace membership. MCP/agent/group/
   skill mutations, secrets/config writes, token management, auth lifecycle,
   user administration, approvals, ad-hoc audit SQL and credential minting
   are unreachable. A test derives the public surface from the committed
   contract and proves table equality.
5. **Two read-only seams.** Write tools are not registered unless
   `MCP_GATEWAY_READ_ONLY=false` **and** `MCP_GATEWAY_TOKEN_WRITE_SCOPE=true`
   (no public endpoint reports token scopes, so the scope gate fails closed),
   and a `ReadOnlyGuard` client plugin refuses non-safe methods that still
   reach the client. The API server remains the authorization boundary.
6. **Runtime.** Annotations `READ_ONLY`/`WRITE_SAFE`/`WRITE_DESTRUCTIVE`,
   `confirm=true` for destructive tools, coded RFC 9457 error preservation
   (code/detail/errors/blockers/request_id) with redaction, correlation ids,
   and deterministic golden tool/error snapshots.
7. **Packaging.** Digest-pinned non-root Dockerfile (same base/uv digests as
   the gateway image) and a tag-gated, operator-approved GHCR workflow.
   Nothing is published and no digest is invented; a catalog entry would
   additionally need a real published digest (ADR 0005).

## Consequences

- Operators get a separate admin MCP without changing the agent data plane
  or the gateway's own MCP surface.
- The tool surface is a subset of the public contract, so a contract change
  is caught by the MCP's contract test as well as the client's.
- Writes require two explicit operator switches plus a write-scope token;
  the MCP cannot verify the token's scopes locally.
- The image and catalog entry remain unpublished/absent until an operator
  approves publication.
