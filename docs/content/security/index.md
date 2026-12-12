---
title: "Security"
section: "Security"
order: 13
---

# Security

## Admin sessions

- The admin UI uses a signed session cookie (`session_cookie_name`).
- Sessions expire after `session_ttl_hours` and are purged in the
  background.
- Set `session_cookie_secure=true` when serving over HTTPS. Configuration is
  rejected outright when `public_base_url` uses `https://` while
  `session_cookie_secure` is `false`.
- The first login bootstraps the admin user; the bootstrap and login endpoints
  (plus `/oauth/register` and `/oauth/token`) are rate-limited to 5 requests
  per 60 seconds per client. Counts live in Postgres (`rate_limit_counters`),
  so the limit is shared across replicas and survives restarts.

## RBAC

- Workspaces contain MCPs, agents, policies, and memberships.
- Policies grant `(mcp_id, tool_name)` permissions to agents.
- `tools/list` is filtered per agent and `tools/call` is enforced server-side.
- Grant caches are invalidated when roles, policies, or agents change — locally
  and on every other replica via Postgres `NOTIFY`
  (`mcp_gateway_policy_grants`). The cache TTL (`rbac_cache_ttl`, default 30s)
  is only a backstop if a notification is missed.
- Per-agent quotas: `agent_tool_calls_per_minute` (default 0 = unlimited)
  caps each agent's permitted tool calls per minute, counted in the same
  Postgres counters. The check runs after RBAC/IP resolution and before
  HITL/cache; over-limit calls are denied and audited as `tool_call_denied`
  with reason `quota_exceeded`.

Agents see namespaced tool names: `{workspace_slug}__{mcp_slug}__{tool_name}`.

## Middlewares

| Middleware | Effect |
| --- | --- |
| Trace ID | Attaches a request trace ID for logs and audits |
| Transport security | Enforces HTTPS/header policy in production |
| Request size limit | Rejects bodies over `max_request_size_mb` |
| Rate limit | Throttles login, bootstrap, `/oauth/register` and `/oauth/token` (Postgres-backed, shared across replicas) |
| Metrics | Counts requests/latency with bounded labels (no body/PII) |

Order, rate-limit rules, and metrics exclusions are declared in
`middleware/registry.py`; `scripts/check_architecture.py --middleware` fails on
duplicate priorities or an auth route without a policy. Stream-safe middlewares
remain raw ASGI so the MCP stream is untouched.

`GET /metrics` is deliberately unauthenticated so Prometheus can scrape it.
Expose it only on an internal network or behind your reverse proxy's ACL; it
carries counts and timings, never tool arguments or credentials. The admin
audit log is different: by default (`audit_arguments_mode=full`) it deliberately
stores full tool arguments, so restrict `/api/admin/audit*` to trusted operators
and secure the ClickHouse store — or set `audit_arguments_mode=keys_hash` to
store only argument keys plus their hash, and `audit_retention_days` to expire
rows with a ClickHouse TTL.

## MCP containers

Containers are hardened by default:

- `--cap-drop=ALL`
- `--security-opt no-new-privileges`
- `--read-only` root filesystem with `tmpfs` for `/tmp` and `/var/tmp`
- `--init`
- Memory, CPU, and PID limits (see [Configuration](../operations/configuration.md))
- stdio MCP containers launch with `--network none` by default: they can
  neither reach the host nor other containers. A catalog entry opts into
  outbound egress only by explicitly naming the gateway network
  (`mcp_gateway_network`); `host`, `bridge`, `default`, and arbitrary network
  names are rejected.

The gateway process environment is scrubbed before spawning the Docker CLI:
`GATEWAY_*`, `UV_*`, `VIRTUAL_ENV`, `PYTHONHOME`, `PYTHONPATH`, and `.venv`
PATH entries never reach MCP containers.

MCP environment variables are delivered through a private `0600` env file in
the daemon-visible `mcp_env_dir` and removed after the container starts. The
shipped Compose stack mounts that directory at the same absolute path on the
host and in the app; `argv` delivery remains an explicit, less-safe override.

## Docker access

The shipped compose stack never mounts the raw Docker socket into the app. A
`socket-proxy` service holds it and allow-lists only the API sections the
gateway needs: containers, images, networks, volumes, and info — plus
`ATTACH=1`, so stdio MCPs can attach to their container's stdin/stdout
(`docker run -i` semantics). The gateway reaches it at
`DOCKER_HOST=tcp://socket-proxy:2375`.

Local Unix sockets and Windows named pipes still work for bare-metal runs.

## Trusted CAs

Trusted CA certificates are stored in the database and written to a bundle at
startup. The bundle is shared with MCP containers through the
`mcp-gateway-ca` named volume (mounted at `/etc/mcp-gateway`). HTTP MCP
connections use the bundle when verifying TLS. The gateway's own OIDC discovery,
token exchange, userinfo and JWKS requests use it too, so a private CA only
needs to be added once.

## Secrets

- Never commit `bootstrap.toml` or real credentials.
- Store credentials as encrypted, write-only secrets in
  **Settings → Security & approvals**.
- Declare MCP credential fields as **Secret** in the catalog; enter the actual
  values when creating the MCP. Secret env values are sealed at rest in
  Postgres with the same envelope encryption as Settings secrets (same
  bootstrap master key); non-secret env values stay plaintext, and the
  stored container snapshot masks every env value, declared secret or not.
- Documentation must use placeholders such as `<catalog env>` or
  `<data volume token>` — never real tokens.

## See also

- [Users, groups & workspace sharing](users-groups-sharing.md) — identities,
  teams, and role-based workspace access
- [HITL approvals](approvals.md) — human-in-the-loop tool approval
- [Agent authentication](../agent-auth.md) — API keys and OIDC
- [Operations → Configuration](../operations/configuration.md) — security-related settings