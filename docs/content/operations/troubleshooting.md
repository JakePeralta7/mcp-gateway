---
title: "Troubleshooting"
section: "Operations"
order: 12
---

# Troubleshooting

## Gateway won't start

| Symptom | Cause | Fix |
|---------|-------|-----|
| Bootstrap env missing/invalid | `MCP_GATEWAY_DATABASE_URL` or `MCP_GATEWAY_MASTER_KEY` unset or malformed (the startup error names the variable only) | Set the PostgreSQL DSN (including password) and regenerate the master key with `python -m mcp_gateway.bootstrap --generate`; see `.env.example` and the [bootstrap guide](../getting-started/bootstrap.md) |
| Config validation error | Invalid value in **Settings** | Fix the value in the admin UI; changes are validated before commit |
| `alembic` migration fails | Model/migration drift | Run `uv run alembic upgrade head` locally; check `test_migrations.py` |
| `docker.sock` permission denied | Socket proxy not running / wrong `docker_socket` | Ensure `socket-proxy` is healthy; check `DOCKER_HOST` |
| `ClickHouse` connection refused | ClickHouse not ready | Compose uses `service_started` not `service_healthy`; app boots degraded |

## MCP container issues

| Symptom | Cause | Fix |
|---------|-------|-----|
| `preflight` fails: image not found | Image not pulled / wrong name | `POST /api/admin/mcps/{id}/pull-image` or check catalog `image` |
| `preflight` fails: `container_port` missing | `transport: http` without port | Set `container_port` via `PUT /api/admin/mcp-catalog/{key}` |
| New catalog entry doesn't appear | Another replica's snapshot is stale | Wait for `LISTEN/NOTIFY` or `POST /api/admin/mcp-catalog/reload` |
| Catalog delete returns `409` | An MCP still references the key | Remove or repoint that MCP, then retry |
| Container crashes immediately | Entrypoint error / missing env | Check `GET /api/admin/mcps/{id}/container-logs` |
| HTTP MCP: connection timeout | Wrong address mode | Check `mcp_http_address_mode` (auto/network/published) |
| HTTP MCP: TLS error | CA bundle missing | Add CA to DB via UI or `ca_bundle_volume` |

## Agent authentication

| Symptom | Cause | Fix |
|---------|-------|-----|
| `401 Missing bearer token` | No `Authorization` header | Include `Bearer <token>` |
| `401 Invalid credentials` | Wrong API key / expired OIDC token | Rotate key (`POST /api/admin/agents/{id}/rotate-key`) or re-login |
| `401 Invalid credentials` (OIDC) | JWT `sub` does not match the agent/owner subject | Check `oidc_subject` on the agent and its owner; re-login if needed |
| `401 Invalid credentials (audience_mismatch)` | Token `aud` is neither `oidc_audience` nor `oidc_client_id` | Set `oidc_audience` to the value the IdP issues; check the `OIDC configuration self-check` startup warnings |
| `401 Invalid credentials (resource_mismatch)` | A gateway token minted for another agent/resource was used | Obtain the token for this agent's `/mcp/{agent_guid}` resource |
| `400 invalid_target` | `resource` names something this gateway does not serve | Use `<public_base_url>/mcp` or `<public_base_url>/mcp/{agent_guid}`; send one distinct value |
| OIDC metadata returns HTML / `JSON Parse error` | `agent_auth_mode` is still `api_key`, so PRM/facade routes are absent | Set `agent_auth_mode=oauth2` and restart the gateway |
| `redirect_uri is not allowed` | MCP client callback differs from `oidc_agent_redirect_uri` | Use the same loopback URI and port in the provider, gateway and client |
| `404` on `/mcp/{guid}` | Agent GUID wrong / agent disabled | Verify GUID in UI; check `enabled=true` |

## Tool calls

| Symptom | Cause | Fix |
|---------|-------|-----|
| Tool not in `tools/list` | RBAC grant missing | Add permission to policy; assign policy to agent |
| `403 tool not allowed` | IP restriction or no grant | Check policy `allowed_ips` entries (`cidr`, `enabled`) and permissions |
| Tool call hangs | MCP server crashed / slow | Check MCP health; `POST /reconnect`; check heartbeat settings |
| Search mode: tool not found | Tool name not exact | Use `gateway__search_tools` first, then exact name in `gateway__call_tool` |

## Audit / ClickHouse

| Symptom | Cause | Fix |
|---------|-------|-----|
| Viewer returns `503` | ClickHouse down | Check ClickHouse logs; rows spool to `audit_spool_dir` |
| Audit rows missing | Spool not drained | Relay runs every 30s; check relay logs |
| Audit spool growing / rows missing in viewer, `spool_pending` present | ClickHouse unreachable or writer degraded: rows buffer in the spool and are invisible until replay (no merged read) | Check `spool_pending.pending_events`/`oldest_age_seconds` on audit responses and the `gateway_audit_spool_*` metrics (see [Observability](observability.md#audit-spool-pending-state-and-alerts)); check the `/readyz` audit leg; verify ClickHouse is up and the per-role credentials are correct ([Database roles](database.md#least-privilege-clickhouse-roles)) — a reader failure 503s the viewer only, a writer/bootstrap failure spools writes. Rows replay within one 30s relay tick of recovery; a write-failure counter increase means rows were lost at append time, not buffered |
| Query timeout | Large result set | Add filters (`workspace_id`, `ts_from`, `ts_to`); reduce `limit` |

## Frontend

| Symptom | Cause | Fix |
|---------|-------|-----|
| `503` on `/` | `web/dist` missing | `docker compose up -d --build app` or `pnpm build` |
| Docs show "Page not found" | Slug mismatch | Slugs derive from the `docs/content/**/*.md` path and frontmatter; check the file location and run `pnpm check:docs` (do not hand-edit `nav.ts` — it is generated) |
| Vite proxy errors | Dev server not running | `cd web && pnpm dev` (port 5173) |

## Common commands

```bash
# Health
curl http://localhost:8001/healthz

# Full status
curl http://localhost:8001/api/health

# Logs
docker compose logs -f app

# DB shell
docker compose exec db psql -U gateway gateway

# ClickHouse shell
docker compose exec clickhouse clickhouse-client --database gateway

# Force migrate
docker compose exec app uv run alembic upgrade head

# View config (secrets redacted; GET /api/admin/config masks them too):
docker compose exec app uv run python -c "
from mcp_gateway.config import settings
from mcp_gateway.config_registry import SECRET_KEYS
d = settings.model_dump()
for k in SECRET_KEYS:
    if d.get(k):
        d[k] = '***'
print(d)"
```

> **Warning:** never paste a raw `settings.model_dump()` into an issue or log.
> The in-process settings hold decrypted secrets (approval/OIDC/webhook); the
> dump above redacts them, and `GET /api/admin/config` masks them by design.

## Getting help

1. Check logs: `docker compose logs -f app`
2. Check health: `curl /healthz` and `curl /api/health`
3. Search existing issues
4. Open a new issue with:
   - `docker compose ps` output
   - Relevant log snippets
   - Config (sanitized — no secrets)
   - Steps to reproduce