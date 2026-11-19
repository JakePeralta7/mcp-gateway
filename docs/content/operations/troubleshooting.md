# Troubleshooting

## Gateway won't start

| Symptom | Cause | Fix |
|---------|-------|-----|
| `pydantic_settings.exceptions.SettingsError` | Unknown `GATEWAY_*` env var | Check spelling; all settings are `extra="forbid"` |
| `alembic` migration fails | Model/migration drift | Run `uv run alembic upgrade head` locally; check `test_migrations.py` |
| `docker.sock` permission denied | Socket proxy not running / wrong `GATEWAY_DOCKER_SOCKET` | Ensure `socket-proxy` is healthy; check `DOCKER_HOST` |
| `ClickHouse` connection refused | ClickHouse not ready | Compose uses `service_started` not `service_healthy`; app boots degraded |

## MCP container issues

| Symptom | Cause | Fix |
|---------|-------|-----|
| `preflight` fails: image not found | Image not pulled / wrong name | `POST /api/admin/mcps/{id}/pull-image` or check catalog `image` |
| `preflight` fails: `container_port` missing | `transport: http` without port | Add `container_port` to catalog YAML |
| Container crashes immediately | Entrypoint error / missing env | Check `GET /api/admin/mcps/{id}/container-logs` |
| HTTP MCP: connection timeout | Wrong address mode | Check `GATEWAY_MCP_HTTP_ADDRESS_MODE` (auto/network/published) |
| HTTP MCP: TLS error | CA bundle missing | Add CA to DB via UI or `GATEWAY_CA_BUNDLE_VOLUME` |

## Agent authentication

| Symptom | Cause | Fix |
|---------|-------|-----|
| `401 Missing bearer token` | No `Authorization` header | Include `Bearer <token>` |
| `401 Invalid credentials` | Wrong API key / expired OIDC token | Rotate key (`POST /api/admin/agents/{id}/rotate-key`) or re-login |
| `403` (OIDC) | `preferred_username` mismatch | JWT username must equal agent owner's username |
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
| Viewer returns `503` | ClickHouse down | Check ClickHouse logs; rows spool to `GATEWAY_AUDIT_SPOOL_DIR` |
| Audit rows missing | Spool not drained | Relay runs every 30s; check relay logs |
| Query timeout | Large result set | Add filters (`workspace_id`, `ts_from`, `ts_to`); reduce `limit` |

## Frontend

| Symptom | Cause | Fix |
|---------|-------|-----|
| `503` on `/` | `web/dist` missing | `docker compose up -d --build app` or `pnpm build` |
| Docs show "Page not found" | Slug mismatch | Check `nav.ts` slug matches `docs/content/**/*.md` path |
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

# View config (sanitized)
docker compose exec app uv run python -c "from mcp_gateway.config import settings; print(settings.model_dump())"
```

## Getting help

1. Check logs: `docker compose logs -f app`
2. Check health: `curl /healthz` and `curl /api/health`
3. Search existing issues
4. Open a new issue with:
   - `docker compose ps` output
   - Relevant log snippets
   - Config (sanitized — no secrets)
   - Steps to reproduce