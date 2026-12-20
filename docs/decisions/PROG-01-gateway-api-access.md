# PROG-01: API access for mcp-gateway

- **Status:** Accepted
- **Date:** 2026-12-20
- **Scope:** mcp-gateway
- **Ecosystem decision:** hub ADR 0022 (`docs/decisions/0022-api-token-client-mcp-program.md`
  in `E:\Git\master`) defines the shared program contract; this record
  records the mcp-gateway-specific choices that implement it.
- **Task:** EAB-78 (wave 5)

## Context

The admin REST API under `/api` authenticated only by session cookie +
CSRF. Programmatic clients (a future Python client and admin MCP) had no
credential: agent `mcpk_` keys authenticate only the `/mcp/{agent_guid}`
data plane, and reusing them for the control plane would mix principals,
paths and lifetimes. The API also had no `/api/v1` prefix, no security
schemes in its committed OpenAPI snapshot, and auto-generated operation IDs
with no rename ratchet.

## Decisions

1. **Principal ownership.** One `api_tokens` table owned by exactly one
   principal: nullable `admin_user_id` / `user_id` foreign keys plus check
   constraint `ck_api_tokens_exactly_one_owner`. Admin-owned tokens may use
   the admin API (minus always-forbidden families); user-owned tokens are
   refused on `/api/admin/*` and use the user/workspace routes.
2. **Prefix and storage.** `mcpapi_` + 32 random bytes (256 bits), distinct
   from `mcpk_`. Only the SHA-256 hex digest is stored (unique index); a
   15-character display prefix is kept separately. Plaintext is returned
   exactly once by create/rotate and never by reads, logs, audit or errors.
3. **Scopes.** `read`/`write` only; write implies read; default read.
   Operation-level classification is pinned in
   `src/mcp_gateway/auth/token_scope_registry.json` with explicit
   read-only overrides for `POST /api/admin/mcps/{mcp_id}/preflight` and
   `POST /api/admin/mcps/{mcp_id}/test`. `POST /api/admin/audit/query` is
   always token-forbidden, so it has no override. No `admin` scope in v1:
   the owner role is the admin boundary.
4. **Forbidden families.** Token auth can never call, whatever the
   method: `/api/auth*` (login/logout/OIDC/token management),
   `/api/setup*`, `/api/admin/bootstrap*`, `/api/admin/config*`,
   `/api/admin/settings*`, `/api/admin/users*`, `/api/approvals*`,
   `POST /api/admin/audit/query`, the MCP catalog administration surface
   (`/api/admin/mcp-catalog*`, `/api/admin/mcps/catalog*`: read models
   repeat header/default values that may be literal credentials), or any
   path ending in `/rotate-key`, `/rotate-token`, `/rotate-credential`.
   Unsafe methods are additionally refused on `/api/admin/agents*`,
   `/api/user/agents*`, `/api/admin/skills*` (catalog and sources),
   `/api/admin/mcps*` (env secrets, reconnect, pull-image; the
   `/container-logs` tail is always refused), and
   `/api/admin/groups*` (identity mutations); the pinned read-only MCP
   preflight/test POSTs remain. User-owned tokens additionally cannot call
   `/api/admin/*`. Enforcement exists in the CSRF middleware (method-aware
   forbidden matrix), the auth dependency (forbidden + principal split +
   scope) and is re-checked in the token-management router.
5. **Auth precedence and CSRF.** An `Authorization: Bearer` header takes
   the token path exclusively; unknown/expired/revoked/disabled-owner
   tokens are one uniform 401 and never fall back to the cookie. CSRF is
   waived only after a database validation of the bearer token, never on
   login/logout/OIDC/token-management/setup/bootstrap paths.
6. **Expiry, rotation, revocation.** `expires_at` is required: 90-day
   default, 365-day maximum, no never-expires option. Revocation is
   immediate and idempotent; rotation is atomic (revoke old, return new
   plaintext once) and create-new-then-revoke-old remains possible.
   `last_used_at` writes are throttled to one per minute and never fail the
   request. Create/rotate are limited to 10 per minute per principal through
   the Postgres fixed-window counters, and 20 active tokens per principal.
7. **Management.** Session-only `POST/GET/DELETE /api/auth/tokens` plus
   `POST /api/auth/tokens/{id}/rotate`, scoped to the owning session
   principal (cross-owner is 404). Web UI: the API access page (available
   to admin and user sessions), with one-time reveal, revoke,
   expiry/status and rotation. Audit events
   `api_token_created`, `api_token_revoked`, `api_token_rotated` carry
   id/name/prefix/scopes only.
8. **Versioned contract.** `/api/v1` is the public programmatic prefix,
   implemented additively by a path-rewrite middleware over the existing
   `/api` routers (same handler, same response; existing UI/session/agent
   behavior unchanged). The explicit allowlist and public operation IDs live
   in `src/mcp_gateway/api/public_contract.py`, exported to
   `api/openapi-v1.json` with `bearerAuth` only and pinned by
   `api/operation-ids.json`. The internal UI snapshot additionally pins its
   operation IDs (`web/src/api/operation-ids.json`) and declares
   `bearerAuth` + `sessionCookie` security per operation.

## Consequences

- Tokens are a control-plane credential, never an agent key; the
  `/mcp/{agent_guid}` path and `mcpk_` handling are untouched (existing
  regression suites still cover them).
- The `/api/v1` alias is a routing rewrite, so both prefixes share one
  implementation and one OpenAPI contract; a future cleanup can flip which
  prefix is primary without a data migration.
- Out of scope for EAB-78: the Python client, the admin MCP server, and
  PyPI/GHCR publication (separate backlog tasks).
- E2E token tests need Postgres + ClickHouse + Docker; static tests cover
  the policy, registry and contract without services.