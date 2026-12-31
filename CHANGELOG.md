# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Changed

- Dev/CI tooling now uses the exact-pinned `quoin-devtools==0.1.0` dev dependency (PyPI, zero core dependencies): `scripts/migration_lint.py` delegates the AST rules, waivers, exemption registry and CLI to `quoin_devtools.migration_lint` while keeping the gateway's repo-root-anchored `alembic/versions` default, explicit `--repo-root`/relative-path handling and relative output form, and `tests/static/test_ci_parity.py` uses `quoin_devtools.ci_parity` for workflow/step parsing and parity comparison while retaining the backend/frontend job-sequence, required-gate and red-path checks. The shared lint now also recognizes existence-guarded drops and auto-discovers an optional `alembic/migration_lint_exemptions.toml`; no gateway revisions or exemptions changed, and `tools/verify.py` and the workflow/verify command lists are unchanged.
- Repository structure normalization (hub ADR 0029): the backend package moved from `src/mcp_gateway/` to a flat `app/` package (imports, entrypoints `app.main:app` / `python -m app`, Hatch wheel config, Alembic, Dockerfile and CI updated together; `clients/python` and `mcp/gateway-admin-mcp` keep their `src/<package>/` + `py.typed` layouts); `bump_version.py` moved to `tools/bump_version.py`; the public API contract moved to `contracts/openapi-v1.json` (operation-ID ratchet `contracts/operation-ids.json`) with client/admin-MCP consumers updated; root-context images normalized to `docker/app.Dockerfile` and `docker/gateway-admin-mcp.Dockerfile` with matching Dockerfile-specific `.dockerignore` files; longer contributor notes consolidated under `docs/development/architecture-notes.md`; added `web/AGENTS.md`, tightened ignore files, and removed absolute host paths from tracked docs.
- Agent JWT audience validation accepts both `oidc_audience` and, in AS-facade mode, the pre-registered `oidc_client_id`, fixing the documented OIDC 401 loop caused by a provider stamping the client id; a best-effort startup self-check now warns about issuer/audience/scope/auth-method mismatches, and agent-auth 401s carry a bounded reason (`audience_mismatch`, `issuer_mismatch`, `token_expired`, `subject_mismatch`, ...) in the body and the `gateway_agent_auth_total` metric.
- Error responses are canonical-only: `detail` is always a string, structured payloads moved to the top-level `code`/`request_id`/`errors`/`blockers` extension members, and the additive `message`, `fields`, `error`, `validation_errors` and `error_code` error-body aliases were removed. **Breaking for external clients** that read a list/object `detail` (validation issues, catalog blockers/preflight payloads) or the removed aliases; read `code`, `errors`, `blockers` and the string `detail` instead.
- Auth primitives now come from the exact-pinned `quoin-auth==0.1.0` package (EAB-1): the CSRF codec/session binding/cookie attribute dictionaries, session-token generation/hashing and setup-token mint/hash/policy are shared implementations, while the gateway keeps its `csrf_secret` custody, `mcp_csrf`/`mcp_admin_session` cookie names and flags (SameSite=strict, Secure by effective setting, per-cookie HttpOnly), session TTL, DB-backed setup-token persistence/rotation and the CLI bypass. **One-time deploy note:** the signed CSRF wire format is now the package's canonical `quoin-csrf-v1` length-prefixed MAC, so outstanding `mcp_csrf` tokens are invalid after the upgrade; the middleware re-mints a fresh cookie on safe `/api` responses and on every `csrf_invalid` 403, and a re-login recovers immediately.
- Request-trust parsing now comes from the exact-pinned `quoin-net==0.1.0` package (EAB-45/ADR 0019): trusted-proxy normalization and matching, the `X-Forwarded-For` chain walk and Host/Origin matching are shared implementations, while the gateway keeps its lenient invalid-entry skip with logging, HOP invalid-hop rule, allowlists, MCP-path scoping and JSON 403 responses. Uvicorn's implicit proxy-header layer is disabled in both launchers (`--no-proxy-headers`) so `trusted_proxies` is the single resolver; a peer previously trusted only by uvicorn's `127.0.0.1` default now needs an explicit `trusted_proxies` entry. Host/Origin comparisons are case-insensitive and Origin allowlist entries are compared after normalization (default port, trailing slash) instead of raw string equality.
- The generic `pg_dump` backup producer plumbing now comes from the exact-pinned `quoin-backup==0.1.0` package (EAB-51/ADR 0020): pg_dump discovery, DSN facts, argv/`PGPASSWORD` environment, staged atomic publication, hashing and the manifest envelope are shared implementations, while the gateway keeps its `MCP_GATEWAY_DATABASE_URL`/`GATEWAY_*` names, its SQLAlchemy database-facts read, the `database`/`separate_custody`/excluded-state/ClickHouse manifest payload and its restore docs. The manifest's `separate_custody` key now precedes `dump` (package envelope order); values are unchanged.
- HTTP RED metrics now come from the exact-pinned `quoin-metrics==0.1.1` package (EAB-52/ADR 0021): the `gateway_http_requests_total`/`gateway_http_request_duration_seconds` pair, its bucket set, route-template resolution, skip-prefix handling, fail-open recording, 500-on-exception behaviour and the text render are shared implementations. Series names, labels (`method`, `endpoint`, `status`) and buckets are unchanged; the OpenTelemetry Prometheus exporter keeps its own instrument-derived series (and `target_info`) while quoin-metrics owns the gateway RED pair, so no series is emitted twice. The `method` label is now bounded (known HTTP verbs are uppercased, anything else collapses to `OTHER`).
- Web frontend consumes `@jakeperalta7/ui-components@1.0.3` from the public npm registry instead of the `web/ui-components` Git submodule (exact pin, no install auth); the `web/icons` submodule is unchanged. `vite.config.ts` imports the shared tooling through the package bare specifier again, dropping the 1.0.1 relative-into-`node_modules` workaround.
- Bootstrap is now environment-only: `MCP_GATEWAY_DATABASE_URL` (required PostgreSQL DSN including the DB password) and `MCP_GATEWAY_MASTER_KEY` (required base64 32-byte master key) replace `bootstrap.toml` and `MCP_GATEWAY_BOOTSTRAP`; no bootstrap file is read or mounted. Missing/invalid values fail fast with names-only errors and secret/DSN values are redacted from repr, validation errors, logs, and child environments. `python -m app.bootstrap --generate` prints a `MCP_GATEWAY_MASTER_KEY=...` env assignment and `--rewrap` reads old/new keys from `MCP_GATEWAY_MASTER_KEY`/`MCP_GATEWAY_NEW_MASTER_KEY` (never argv). Existing deployments translate old file values into the two env vars (same key bytes keep stored secrets readable) and remove the file; compose assembles the DSN from Postgres env vars and requires `MCP_GATEWAY_MASTER_KEY` from host env via fail-fast interpolation (`.env.example` replaces `bootstrap.toml.example`). Legacy one-time fresh-DB `GATEWAY_*` seed behavior is unchanged.

### Added

- RFC 8707 `resource` validation at the AS-facade authorize/token endpoints (PRM root or per-agent URL; `invalid_target` otherwise, distinct multiple values rejected) and per-agent token binding: a successful token exchange with a valid `resource` returns a short-lived gateway-signed `mcpgt_` token whose `aud`/`agent` claims are enforced at `/mcp/{agent_guid}`, so an agent-A token is rejected on agent B even for the same owner. Upstream IdP tokens and clients that send no `resource` keep the legacy owner-level contract.
- Standalone Python client in `clients/python` (distribution `mcp-gateway-client`, import `mcp_gateway_client`) for the `/api/v1` public API (EAB-79, hub ADR 0012/0022): generated wire models from the committed public contract, an operation registry covering all 57 public operations, bearer-only transport with a `SecretStr` token (TLS on, redirects off, bounded timeouts), typed RFC 9457 errors, safe-method retries, list-envelope pagination, typed resources plus sync/async facades, fake test transports, an independent `uv.lock`, a CI job and a tag-gated PyPI Trusted Publishing workflow (operator-gated; nothing is published by this change).
- Standalone admin MCP server in `mcp/gateway-admin-mcp` (distribution `mcp-gateway-admin-mcp`, import `gateway_admin_mcp`) over the `/api/v1` public API via `mcp-gateway-client` (EAB-80, hub ADR 0022): a curated 56-tool allowlist (all public operations except the gateway-wide cache flush), read-only by default with write tools gated on `MCP_GATEWAY_READ_ONLY=false` plus a declared write-scope token, `confirm=true` for destructive tools, a `ReadOnlyGuard` at registration and the client seam, coded RFC 9457 error mapping with secret redaction, correlation ids, deterministic golden snapshots, an opt-in seeded integration suite, a digest-pinned non-root Dockerfile and a tag-gated operator-approved GHCR workflow (nothing is published; no catalog entry - admin tools are never added to `/mcp/{agent_guid}`).
- REST API tokens (`mcpapi_`) for the admin API (EAB-78, hub ADR 0022): read/write scopes with an operation-level registry, required expiry (90-day default, 365 maximum), immediate revocation, atomic rotation, throttled last-used tracking, audit events, `Cache-Control: no-store` on token-authenticated responses, and a session-only management API (`/api/auth/tokens`) with an API access page for admin and user sessions. Admin-owned and user-owned tokens are split: user tokens cannot call `/api/admin/*`, and no token can reach token management, the auth lifecycle, config/settings/secrets, user administration, approvals, ad-hoc audit SQL, MCP catalog administration (read models repeat header/default values), or agent/skill credential creation or rotation. Unsafe methods are also refused on MCP configuration writes, skill catalog/source mutations and group identity mutations. Agent `mcpk_` keys on `/mcp/{agent_guid}` are unchanged.
- Versioned public API contract under `/api/v1` (an additive alias of the existing `/api` routes): a committed allowlist OpenAPI document (`contracts/openapi-v1.json`) with `bearerAuth` only, plus pinned public and internal operation-ID ratchets.
- Settings UI exposes safe hot-reloadable runtime tuning: `rbac_cache_ttl` under Tools & discovery and `db_retry_max_attempts`/`db_retry_base_delay_ms`/`db_retry_max_delay_ms` in a new Database section, with preserved bounds and accurate `restart_required=false` metadata; deployment-only wiring stays hidden and documented.
- Accessible post-save restart notice in Settings listing saved `restart_required` fields ("Restart mcp-gateway to apply: …").
- Configuration reference documents the ADR 0009 two-class mapping (bootstrap/deployment-only vs UI-owned runtime settings, write-only secrets, restart-required behavior) and the synced deployment-only hidden-key list; `audit_spool_max_mb` is documented as the visible runtime tuning key it is.
- Generic `pg_dump` backup producer with a fail-closed manifest pair rule and restore documentation (T69-Gateway).
- Prometheus symptom-based alert rules and operator runbooks for the gateway (T67-Gateway).
- JSON log formatter using the fleet log vocabulary, with source redaction (T65b).
- Audit spool metrics, alarms, and read visibility (T28b).
- Per-role ClickHouse credentials, with an audit readiness leg on `/readyz` that stays unavailable until the failure stamp clears (T28a).
- Prompts serving (list/get) with `prompts/list_changed`, forwarding downstream prompt changes via the listen driver (T31).
- Resources serving (list/read/templates/subscribe) with `resources/list_changed`, subscribe rollback, and listen-driver lifecycle handling (T30b).
- Primitives substrate: capability/inventory capture, URI namespacing, and per-agent visibility, with bounded page walks (T30a).
- Per-session `tools/list_changed` propagation, including the sessionful recovery contract (T27b).
- Deterministic paginated `tools/list` with `ttlMs`/`cacheScope` passthrough (T27a).
- Staged catalog revisions with preflight-gated promote/rollback, HITL post-promotion recheck, and a catalog revisions admin UI (T25a/T25b).
- Network tiers for launched MCPs, plus an allowlist egress proxy and internal proxied tier (T24a/T24b).
- Agent key rotation reminders at a 90-day age threshold, with `key_issued_at` so rotation resets the reminder clock (T22a).
- Class-based grants with HITL confirm fallback (T17/D5).
- `X-Request-ID` echoed on the admin API and bound to logs.
- Unified `/readyz` checks body, JSON 404 responses for unknown API paths, and an app healthcheck.
- Vite `preloadError` handler that reloads on stale-chunk load failures.
- Alembic expand/contract migration lint for migration safety (T60a).
- Repository governance files: `CODEOWNERS` and a pull request template (T78-M).

### Changed

- Finite audit spool cap default (counting `.dead` entries) and a catalog revision retention window, with staged catalog revisions pinned (T68c).
- Database connection pools gained explicit timeouts, a finite recycle default, and a connection budget (T64b).
- Audit retention default is now 90 days, with full tool arguments pinned (D7).
- GitHub MCP catalog entry migrated to ghcr v2.3.0 (50 tools, including Actions).
- Audit, configured-MCP, policy, and revision state moved to URL search params in the web UI.
- Policy form dialog piloted on a React Hook Form + Zod bridge in the web UI (T56).
- Web `apiFetch` forwards abort signals, applies a fetch timeout and retry policy, and classifies body-read failures (timeout/network/caller abort).
- Framework errors now use a uniform error shape; HTTP transport without a target fails fast.

### Fixed

- Catalog recheck is lease-gated against stale handles (T25b fix).
- Cursor signing key is resolved lazily from `approval_secret` (T27a fix).
- Class grants round-trip through the policy editor; `'*'` and `tool_class` grants are rejected (T17 fix).
- MCP containers in volume mode fall back to the default CA bundle path when the manager bundle path is unset.

### Removed

- Runtime API documentation endpoints are disabled.

### Security

- OIDC groups-claim allowlist gate for human login; group membership is evaluated from validated `id_token` claims only (T71).
- Signed, session-bound double-submit CSRF protection for cookie writes (D6).
- Catalog and infra images digest-pinned, with a floating-`latest` allowlist; ClickHouse pinned by digest with its write flags surfaced in the catalog (T21a/D3).
- LAN-direct deployment hardening: non-root app user and read-only rootfs.
- Framework errors no longer leak internal exception detail (`str(exc)` dropped from error responses).
- Cross-owner resource template leak fixed in resources serving (T30b fix).
