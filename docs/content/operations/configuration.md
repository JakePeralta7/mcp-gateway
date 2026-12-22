---
title: "Configuration"
section: "Operations"
order: 9
---

# Configuration reference

Runtime configuration is stored in Postgres and edited in the admin UI. The
only out-of-band inputs are two bootstrap environment variables:
`MCP_GATEWAY_DATABASE_URL` (PostgreSQL DSN including the DB password) and
`MCP_GATEWAY_MASTER_KEY` (base64 32-byte key encrypting stored secrets). There
is no `bootstrap.toml` file. No other environment variable (including a
private prefix), dotenv file, or secret file can override application settings
at runtime; `DOCKER_HOST` and `COMPOSE_PROJECT_NAME` remain deployment wiring
for the container runtime.

One seed-once exception: when the database is first created, legacy
`GATEWAY_*` environment values are imported into Postgres once (the shipped
Docker image sets a few, such as `GATEWAY_FRONTEND_MODE=dist`). After that
first seed the database rows are authoritative and the environment variables
are ignored, even if they remain set.

> Source of truth: `src/mcp_gateway/config_registry.py` (types, seed defaults,
> validation, UI metadata, wizard metadata, and section labels) and the
> `app_config` / `app_secrets` tables (values). `Settings` mirrors the registry
> fields for startup; `scripts/check_architecture.py --config` fails on drift.

## Configuration classes (ADR 0009 standard)

This gateway follows the unified settings/setup standard: configuration is split
into two classes, and the environment is never a live configuration source.

| Class | Where it lives | What belongs there |
| --- | --- | --- |
| Bootstrap / deployment-only | `MCP_GATEWAY_DATABASE_URL`, `MCP_GATEWAY_MASTER_KEY`, compose/Docker wiring | Postgres DSN (including DB password) in `MCP_GATEWAY_DATABASE_URL`, master key in `MCP_GATEWAY_MASTER_KEY`, `DOCKER_HOST` / `COMPOSE_PROJECT_NAME` container wiring, and the deployment-only registry keys listed [below](#deployment-only-keys-hidden-from-settings). Never editable in Settings. |
| Runtime settings | Postgres `app_config` / `app_secrets`, edited only through the authenticated admin Settings UI/API | Every ordinary operator setting: auth/OIDC, tool exposure, MCP runtime limits, container limits, ordinary runtime tuning such as `rbac_cache_ttl` and `db_retry_*`, security/approvals, retention, and audit/observability. |

- **No runtime environment configuration**: `GATEWAY_*` (and the former private
  prefix) are inert after the one-time fresh-DB seed described above. There is no
  env fallback, dotenv file, or secret file read at request time. The setup
  wizard writes the same database tables as Settings.
- **Secrets are write-only**: stored envelope-encrypted in `app_secrets`; reads
  return only metadata, configured state, and a masked hint (never the value,
  ciphertext, or a reversible hint). In the Settings UI and setup wizard,
  setting/replacing and clearing a secret are part of the form draft: they are
  written only when the form is saved, in the same transaction and revision as
  ordinary values, and the discard/leave guard covers them. Each save is
  audited; secret values never appear in logs, errors, audit details, or API
  responses. The admin API takes both in one call: `PUT /api/admin/config`
  with `changes` and `secrets` (`{"key": "value"}` to set/replace,
  `{"key": null}` to clear). The older `PUT`/`DELETE
  /api/admin/config/secrets/{key}` endpoints remain for non-UI clients but are
  deprecated and write immediately, outside the form draft.
- **Restart-required behavior**: a key marked `restart_required` is persisted
  and validated immediately but only takes effect on the next app start. It is
  shown with a restart badge (`pending_restart` once saved) and the Settings save
  flow shows an accessible post-save notice listing the saved restart-required
  fields. Keys not marked `restart_required` are hot-reloaded across replicas
  over Postgres `LISTEN/NOTIFY`; the UI never claims a restart-required change
  applied live.

Changes are validated and audited. Keys marked `restart_required` in the UI are
applied on the next app start; other keys are hot-reloaded across replicas over
Postgres `LISTEN/NOTIFY`. Secrets are write-only and draft-saved with the
form: the UI shows Configured/Not set plus any pending replace/clear state,
never the stored value.

Settings uses one flat, task-oriented sidebar level (no in-page tabs). Section
titles, field labels, ordering, group cards (`ui_group` / `ui_group_label`),
advanced disclosures (`advanced`), the registry seed `default` (non-secret keys
only) and wizard visibility come from `/api/admin/config`; the UI does not keep a
second metadata list. Each section renders its groups as collapsible cards: every group, basic
or advanced, has a disclosure toggle, with basic groups starting expanded
and advanced groups collapsed behind a labelled `Advanced: …` disclosure.
A group deep-links as `/settings/<section>#<group-id>`. Groups gated by
`visible_when` (when every field in the group shares it) stay available with an
explanatory note when inactive and open automatically when active;
unconfigured secrets start expanded, every group can still be collapsed
manually, and secret keep/replace/clear changes stay in the section draft and
save with it. Saving is
per section, Discard resets only the active section, and discarding every
section is confirmed in the leave dialog. Old section URLs such as
`/settings/auth`, `/settings/cache`, and `/settings/observability` still redirect
to their new equivalents. Deployment wiring is intentionally **not** shown in the Settings UI;
see [Deployment-only keys](#deployment-only-keys-hidden-from-settings).

## Settings → General

| Setting | Default | Purpose |
| --- | --- | --- |
| `app_name` | `mcp-gateway` | Name shown in the UI |
| `public_base_url` | `""` | Public base URL for agent MCP URLs and RFC 9728 metadata |
| `log_level` | `info` | Log level |

## Settings → Authentication

| Setting | Default | Purpose |
| --- | --- | --- |
| `agent_auth_mode` | `api_key` | `api_key` or `oauth2` |
| `session_cookie_name` | `mcp_admin_session` | Admin session cookie name |
| `session_cookie_secure` | `false` | Must be `true` when `public_base_url` uses HTTPS (the combination is rejected otherwise) |
| `session_ttl_hours` | `12` | Admin/user session lifetime |
| `agent_key_prefix` | `mcpk_` | Prefix for generated agent API keys |

## Settings → SSO / OIDC

Used when `agent_auth_mode=oauth2`. The client secret is grouped here because it
belongs to the AS facade, but it remains write-only.

| Setting | Default | Purpose |
| --- | --- | --- |
| `oidc_issuer_url` | *required* | Provider issuer URL |
| `oidc_audience` | `mcp-gateway` | Expected token audience |
| `oidc_role_claim` | `groups` | OIDC claim carrying group memberships for the human-login gate |
| `oidc_allowed_groups` | *unset* | Issuer groups whose members may sign in via OIDC; unset/empty fails human OIDC login closed |
| `oidc_jwks_cache_ttl` | `3600` | JWKS cache TTL (seconds); a `Cache-Control: max-age` from the issuer can only shorten it. A token failing against the cached keys (unknown `kid` or bad signature, e.g. after key rotation) triggers one refetch, rate-limited to at most one per 30 seconds |
| `oidc_ssl_verify` | `true` | Verify provider TLS (set `false` for dev) |
| `oidc_client_id` | *required in oauth2 mode* | Pre-registered provider client; enables the AS facade |
| `oidc_client_secret` | *optional* | Provider client secret (write-only) |
| `oidc_redirect_uri` | *required in oauth2 mode* | Admin UI login callback URL |
| `oidc_agent_redirect_uri` | *required in oauth2 mode* | Loopback callback for MCP clients using the AS facade |

In `oauth2` mode the gateway rejects the configuration unless
`oidc_client_id` and both redirect URIs are set.

### Human OIDC login gate

Human OIDC login (the admin UI sign-in) is membership-gated, independent of
`agent_auth_mode`: only subjects whose validated ID token's groups claim
intersects `oidc_allowed_groups` are provisioned or logged in (userinfo
values never satisfy the gate). The claim name is `oidc_role_claim`
(default `groups`); the authorize leg requests the `groups` scope
(`openid profile email groups`) so the issuer emits it in the ID token.

Operator checklist:

1. At the issuer, create the group(s) that may sign in to this gateway and
   grant this client access for those groups, so the `groups` claim is
   emitted for members (for example with Pocket ID: create the group, then
   allow it on this client's Access settings).
2. In **Settings → SSO / OIDC**, set `oidc_allowed_groups` to the group
   names exactly as the issuer emits them (matching is case-sensitive),
   and confirm `oidc_role_claim` names the claim your issuer populates.
   Restart the gateway to apply it (like the other SSO/OIDC settings,
   this key takes effect on restart).
3. Leave the gate unset only while OIDC login is disabled: with an issuer
   and client configured but `oidc_allowed_groups` empty, every human OIDC
   login fails closed (generic error, no account created, no session).

The claim is a membership test only: it never grants roles or workspace
memberships, and password login plus agent `api_key` auth
(`agent_auth_mode=api_key`) are unaffected.

## Settings → Tools & discovery

| Setting | Default | Purpose |
| --- | --- | --- |
| `tool_exposure_mode` | `full` | `full` or `search` |
| `tool_search_strategy` | `bm25` | `bm25` or `regex` |
| `tool_search_max_results` | `5` | Max tools per search |
| `tool_search_min_tools` | `0` | Min tools to engage search (0 = always) |
| `tool_search_always_visible` | `""` | Comma-separated pinned tool names |
| `tool_search_result_format` | `json` | `json` or `markdown` |
| `tool_cache_ttl_seconds` | `3600` | Tool-call result cache TTL (0 disables); only tools annotated `readOnlyHint` are cached (`idempotentHint` alone does not enable caching) |
| `tool_cache_max_entries` | `10000` | Tool-call result cache size bound |
| `rbac_cache_ttl` | `30` | Grant cache TTL backstop in seconds (minimum 1); policy/agent changes also invalidate other replicas immediately via Postgres `NOTIFY` on channel `mcp_gateway_policy_grants`. Hot-reloaded across replicas |

## Settings → Skills sync

Global defaults for git-backed skill sources (see [Git sources](../skills/source-sync.md)).

| Setting | Default | Purpose |
| --- | --- | --- |
| `skills_sync_poll_seconds` | `60` | How often the scheduler checks for due sources |
| `skills_sync_default_interval` | `3600` | Per-source interval when a source does not set one |
| `skills_sync_min_interval` | `300` | Minimum per-source interval (5 minutes) |
| `skills_sync_max_repo_bytes` | `33554432` | Bytes read from one repository per sync |
| `skills_sync_max_skills` | `256` | Maximum `SKILL.md` bundles per source sync |
| `skills_sync_fetch_timeout_seconds` | `300` | Wall-clock budget for one source fetch; bounds a hung server |
| `skills_sync_allowed_hosts` | `[]` | HTTPS hosts allowed as sources (exact or `*.suffix`); empty blocks every source |
| `skills_sync_revision_retention` | `20` | Sync revisions kept per source (0 = keep all) |
| `skills_sync_auto_apply_default` | `false` | Default auto-apply for new sources (review-first when false) |
## Settings → MCP servers

| Setting | Default | Purpose |
| --- | --- | --- |
| `mcp_heartbeat_interval_seconds` | `15` | Watchdog interval (0 disables) |
| `mcp_heartbeat_timeout_seconds` | `5` | Watchdog timeout |
| `mcp_http_address_mode` | `auto` | `auto` / `network` / `published` |
| `mcp_env_delivery` | `auto` | `auto` / `env_file` / `argv` |
| `mcp_http_connect_timeout_seconds` | `60` | HTTP MCP startup probe timeout |
| `mcp_http_probe_interval_seconds` | `0.5` | HTTP MCP probe interval |
| `mcp_http_request_timeout_seconds` | `30` | Outbound HTTP MCP request timeout |
| `mcp_http_sse_read_timeout_seconds` | `300` | SSE read timeout |
| `connection_event_retention_days` | `90` | Retain MCP connection events this many days (default 90; 0 = forever, a deliberate opt-out); older rows are deleted by the periodic retention sweep |
| `catalog_revision_retention` | `5` | MCP catalog revisions retained beyond the currently promoted revision (default 5; 0 = keep all); older eligible (superseded/rejected) revisions are trimmed on promotion/rollback and at startup-sync capture — the promoted revision, the one-step-rollback revision, the latest revision, staged revisions and in-flight HITL re-checks are always kept |

## Settings → Containers & resources

| Setting | Default | Purpose |
| --- | --- | --- |
| `container_runtime` | `auto` | `docker`, `podman`, or `auto` (Docker first, then Podman) |
| `docker_cli_timeout_seconds` | `30` | Upper bound for one container-runtime CLI call |
| `docker_default_pull_policy` | `missing` | `missing` / `always` / `never` |
| `mcp_memory_limit_mb` | `512` | Per-MCP memory limit (MB) |
| `mcp_cpus_limit` | `1.0` | Per-MCP CPU limit |
| `mcp_pids_limit` | `256` | Per-MCP PID limit |
| `mcp_container_stop_timeout_seconds` | `10` | Grace period before a stopping MCP is killed |

Set a resource limit to `0` to disable it (not recommended for production).
The runtime abstraction lives in `src/mcp_gateway/mcps/runtime/`; the Docker
and Podman backends share one `ContainerRuntime` protocol.

## Settings → Database

Transient-error retry tuning. These values are read from the database config
snapshot at retry time and hot-reload without a restart (minimum `1` attempt or
millisecond). Postgres pool and statement-timeout knobs are deployment wiring
and stay hidden ([Deployment-only keys](#deployment-only-keys-hidden-from-settings)).

| Setting | Default | Purpose |
| --- | --- | --- |
| `db_retry_max_attempts` | `3` | Maximum attempts for transient database errors |
| `db_retry_base_delay_ms` | `100` | Base exponential-backoff delay for database retries (ms) |
| `db_retry_max_delay_ms` | `5000` | Maximum backoff delay for database retries (ms) |

## Settings → Security & approvals

| Setting | Default | Purpose |
| --- | --- | --- |
| `max_request_size_mb` | `50` | Max request body size |
| `allowed_origins` | local dev URLs | Comma-separated allowed `Origin` headers |
| `allowed_hosts` | local dev hosts | Comma-separated allowed `Host` headers |
| `trusted_proxies` | `""` | Comma-separated CIDRs for `X-Forwarded-For` |
| `hitl_timeout_seconds` | `300` | Approval waiting timeout (5 min) |
| `agent_tool_calls_per_minute` | `0` | Max tool calls per agent per minute across all replicas (0 = unlimited); over-limit calls are denied before HITL/cache and audited (`tool_call_denied`, reason `quota_exceeded`) |
| `approval_retention_days` | `90` | Days after a decided approval before its stored arguments are purged to `{}` (default 90; 0 = keep indefinitely); pending approvals are never purged, row metadata is kept |
| `approval_secret` | *generated* | HMAC key for HITL approve/reject links (write-only) |
| `webhook_secret` | `""` | HMAC key for outbound HITL webhooks (write-only) |

Approvers may be served by any replica. Decisions are broadcast over Postgres
`NOTIFY`; a 1-second fallback poll still runs, so no extra configuration is
needed for multi-replica deployments.

`POST /api/auth/login`, `POST /api/admin/bootstrap`, `POST /oauth/register`, and
`POST /oauth/token` are limited to **5 requests per 60 seconds per client IP**.
The limiter counts in Postgres (`rate_limit_counters`, fixed windows with an
atomic upsert per hit), so the budget is shared by every replica and survives
restarts — no external limiter service is needed. Expired windows are deleted
opportunistically on each hit. The same counters enforce
`agent_tool_calls_per_minute` per agent. (Deployments that stored an explicit
`rbac_cache_ttl` before this changed keep their stored value; new installs
default to 30 seconds.)

## Settings → Monitoring & audit

| Setting | Default | Purpose |
| --- | --- | --- |
| `clickhouse_url` | `http://clickhouse:8123` | ClickHouse HTTP endpoint for audit logs |
| `clickhouse_database` | `gateway` | ClickHouse database for audit logs (plain identifier only) |
| `clickhouse_user` | `""` | Legacy ClickHouse user for audit logs, used by any role without a specific pair; empty uses the server default user |
| `clickhouse_password` | `""` (secret) | Legacy ClickHouse password for audit logs; empty for a passwordless user |
| `clickhouse_bootstrap_user` | `""` | ClickHouse bootstrap user (schema DDL at startup/recovery); empty falls back to `clickhouse_user` |
| `clickhouse_bootstrap_password` | `""` (secret) | ClickHouse bootstrap password; empty falls back to `clickhouse_password` only when the bootstrap user is also empty |
| `clickhouse_writer_user` | `""` | ClickHouse writer user (audit inserts, spool replay, dedupe reads); empty falls back to `clickhouse_user` |
| `clickhouse_writer_password` | `""` (secret) | ClickHouse writer password; empty falls back to `clickhouse_password` only when the writer user is also empty |
| `clickhouse_reader_user` | `""` | ClickHouse reader user (admin audit viewer queries); empty falls back to `clickhouse_user` |
| `clickhouse_reader_password` | `""` (secret) | ClickHouse reader password; empty falls back to `clickhouse_password` only when the reader user is also empty |
| `audit_spool_max_mb` | `100` | Spool byte cap in MiB per replica (default 100; 0 = unbounded, a deliberate opt-out); restart required (applied on next app start); the active spool and the `.dead` quarantine file share one budget — beyond the cap the oldest rows are dropped (`.dead` first) with a loud log + `gateway_audit_spool_dropped_total` / `gateway_audit_spool_dead_dropped_total` metrics (data loss by design) |
| `audit_retention_days` | `90` | Retain ClickHouse audit rows this many days (default 90; 0 = forever, a deliberate opt-out). When > 0, a table TTL (`ts + INTERVAL n DAY`) is applied at schema ensure on startup; returning to 0 does **not** remove an existing TTL — run `ALTER TABLE audit_logs REMOVE TTL` manually |
| `audit_arguments_mode` | `full` | `full` stores complete tool-call argument values in audit rows (the D7 default; values may include secrets/PII, now bounded by the 90-day `audit_retention_days` default); `keys_hash` stores only argument keys plus their hash (applies to ClickHouse rows and the spool); approvals keep their arguments while pending/decided regardless |
| `environment` | `development` | `deployment.environment` resource attribute |
| `otel_exporter_otlp_endpoint` | `""` | OTLP collector URL; empty disables trace export (spans are dropped, no console exporter) |
| `otel_exporter_otlp_protocol` | `grpc` | `grpc` or `http` |

Prometheus metrics are always served at `/metrics` — see
[Observability](observability.md).

## Trusted CAs

Private certificate authorities are managed as records in
**Settings → Trusted CAs** (`/settings/trusted-cas`), not as scalar settings.
The generated bundle is shared with HTTP MCP connections and with the gateway's
OIDC discovery, token, userinfo, and JWKS requests. Adding or removing a CA does
not require a restart.

## Deployment-only keys (hidden from Settings)

These keys are the `UI_HIDDEN_KEYS` set in `config_registry.py`. They remain in
the registry, load and validate normally, and are readable/writable through the
admin config API, but are deliberately absent from the Settings UI. They cover
pure deployment/bootstrap wiring: bind address and process mode (`host`,
`port`, `frontend_mode`, `vite_dev_url`, `web_dist_dir`), container-runtime
wiring and shared paths/networks (`docker_socket`, `compose_project`,
`mcp_env_dir`, `mcp_*_network`, `ca_bundle_*`), the audit spool directory
(`audit_spool_dir`), first-run state (`setup_completed`), and the finite
Postgres pool/timeout budget (`db_pool_*`, `db_max_overflow`,
`db_statement_timeout_ms`), which must match the Compose deployment. Everything
else in the registry is UI-owned, including ordinary hot-reloadable runtime
tuning (`rbac_cache_ttl`, `db_retry_*`). `audit_spool_max_mb` is also editable
in Settings but is `restart_required` (applied on next app start), unlike
those live keys.

| Setting | Default | Purpose |
| --- | --- | --- |
| `MCP_GATEWAY_DATABASE_URL` | *required* (compose assembles `postgresql+asyncpg://<POSTGRES_USER>:<POSTGRES_PASSWORD>@db:5432/<POSTGRES_DB>`, dev defaults `gateway`/`gateway`/`gateway`) | PostgreSQL DSN including the DB password (bootstrap only; never logged or echoed) |
| `MCP_GATEWAY_MASTER_KEY` | *required* | Base64-encoded 32-byte key encrypting `app_secrets` (bootstrap only; never logged or echoed) |
| `host` | `127.0.0.1` | HTTP bind address |
| `port` | `8000` | HTTP bind port |
| `frontend_mode` | `auto` | `auto` / `dist` / `vite` |
| `vite_dev_url` | `http://localhost:5173` | Dev frontend target |
| `web_dist_dir` | `web/dist` | Built frontend directory |
| `docker_socket` | `/var/run/docker.sock` | Docker endpoint (Windows: `npipe:////./pipe/docker_engine`) |
| `compose_project` | *optional* | Compose label for spawned MCP containers |
| `mcp_env_dir` | `/var/lib/mcp-gateway/env` | Shared directory for private MCP env files |
| `mcp_gateway_network` | `mcp-gateway-net` | Docker network shared with HTTP MCPs (gateway tier) |
| `mcp_egress_network` | `mcp-egress-net` | Docker network for open-egress-tier MCPs (NAT); the app is NOT attached (T24a) — must differ from `mcp_gateway_network` and `mcp_proxied_network` |
| `mcp_proxied_network` | `mcp-proxied-egress-net` | Internal Docker network for proxied-egress MCPs; outbound only via the `egress-proxy` allowlist service; the app is NOT attached (T24b) |
| `ca_bundle_path` | *temp file* | Host PEM bundle path (bare metal) |
| `ca_bundle_volume` | *optional* | Named Docker volume (containerized) |
| `audit_spool_dir` | `/var/lib/mcp-gateway/spool` | Fail-open audit spool (JSONL); created on startup when missing (the OS temp dir is only a fallback if creation fails) |
| `setup_completed` | `false` | First-run wizard status, maintained by the setup API |
| `db_pool_size` | `5` | Steady-state connections in the main Postgres pool (LISTEN connections use dedicated NullPool engines and never drain this pool; see the connection budget in [Database](database.md)) |
| `db_max_overflow` | `5` | Extra connections the main Postgres pool may open beyond `db_pool_size` (code default for new installs; persisted installs keep their row until an operator adopts 5) |
| `db_pool_recycle_seconds` | `3600` | Seconds before a pooled connection is recycled (`-1` = never, the persisted value on older installs until an operator adopts a finite value); bounds connection age across a Postgres failover |
| `db_pool_timeout_seconds` | `30` | Seconds a borrower waits for a pooled connection before failing fast (pool_timeout) |
| `db_statement_timeout_ms` | `60000` | Per-connection Postgres statement_timeout for the main pool in ms (0 disables; always transmitted including 0; LISTEN/migration connections always run with 0) |

On Windows local Docker, set `docker_socket=npipe:////./pipe/docker_engine`
through the config API or a deployment-time import. Docker's own `DOCKER_HOST`
variable is honoured by the container runtime and takes precedence over
`docker_socket`.

### Bootstrap environment reference

The gateway reads only the two bootstrap variables below at startup. Missing or
malformed values fail fast with a names-only error (never the DSN/password/key
value); there is no default master key or default database password. Compose
passes `MCP_GATEWAY_DATABASE_URL` assembled from the Postgres service variables
and requires host `MCP_GATEWAY_MASTER_KEY` via fail-fast interpolation; see
`.env.example`.

- **Generate a key:** `uv run python -m mcp_gateway.bootstrap --generate`
  prints `MCP_GATEWAY_MASTER_KEY=<base64 32-byte key>`.
- **Rotate a key:** set the new key in `MCP_GATEWAY_NEW_MASTER_KEY` alongside
  the current `MCP_GATEWAY_MASTER_KEY`, run
  `uv run python -m mcp_gateway.bootstrap --rewrap`, then promote the new key
  to `MCP_GATEWAY_MASTER_KEY` and restart. Keys are read only from env, never
  from command-line arguments.
- **Migrating from `bootstrap.toml`:** move `[bootstrap].database_url` to
  `MCP_GATEWAY_DATABASE_URL` and `[bootstrap].master_key` to
  `MCP_GATEWAY_MASTER_KEY` (same key bytes keep existing encrypted secrets
  readable), then remove the file and its compose mount. `MCP_GATEWAY_BOOTSTRAP`
  and runtime `GATEWAY_*` values are ignored.

Check the effective in-process config through the admin config API
(`GET /api/admin/config`, session-authenticated), which masks secret values.
Never paste a raw `settings.model_dump()` into logs or issues: the in-process
settings hold decrypted secrets. If you must dump locally, redact first:

```bash
uv run python -c "
from mcp_gateway.config import settings
from mcp_gateway.config_registry import SECRET_KEYS
d = settings.model_dump()
for k in SECRET_KEYS | {"database_url"}:
    if d.get(k):
        d[k] = '***'
print(d)"
```
