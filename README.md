# mcp-gateway

Centralized proxy between AI agents and downstream MCP tools with RBAC, audit,
tool search/cache, HITL approvals, and an admin UI.

Agents connect to a per-agent Streamable HTTP endpoint (`/mcp/{agent_guid}`)
and are granted fine-grained access to tools served by MCP servers the gateway
supervises. Admins manage workspaces, MCPs, roles, agents, audit logs, and
settings through the web UI (`web/`) and admin API.

## Quick start

```bash
cp .env.example .env
uv run python -m app.bootstrap --generate   # paste into MCP_GATEWAY_MASTER_KEY in .env
docker compose up -d --build                # gateway + Postgres + ClickHouse
docker compose logs -f app
```

The admin UI is served at <http://localhost:8001> (compose maps host
`${MCP_GATEWAY_PORT:-8001}` to container port `80`). The first-run wizard
creates the admin account, saves core settings in Postgres, and marks setup
complete. Running bare metal (`uv run uvicorn app.main:app --reload --port 8000`),
the UI is on `http://127.0.0.1:8000` and Vite dev runs on `:5173`.

Production uses the base Compose file explicitly (there is no auto-loaded
override): `docker compose -f compose.yaml up -d --build`.

## Layout

| Path | Purpose |
| --- | --- |
| `app/` | Deployable FastAPI backend package |
| `web/` | React + Vite admin SPA and in-app docs (`docs/content/` at `/docs`) |
| `clients/python/` | Independently released Python client (`mcp-gateway-client`) |
| `mcp/gateway-admin-mcp/` | Independently released stdio admin MCP server |
| `contracts/` | Canonical public API contract `openapi-v1.json` |
| `alembic/`, `alembic.ini` | Database migrations (owned by the ORM; upgrade runs at boot) |
| `docker/` | `app.Dockerfile`, `gateway-admin-mcp.Dockerfile`, matching `.dockerignore` files, proxy/init assets |
| `docs/` | User docs (`docs/content/`), contributor notes (`docs/development/`), pin ledger (ecosystem ADRs live only in the master hub) |
| `tests/`, `scripts/`, `tools/` | Test suites, architecture/export gates, CI-wired tooling (`tools/verify.py`, `tools/bump_version.py`) |
| `compose.yaml` | Canonical stack entrypoint (base file; no override) |
| `.env.example` | Documented bootstrap environment inputs |

## Documentation

- User, operator, and API documentation: [`docs/content/index.md`](docs/content/index.md)
  (rendered in-app at `/docs`; rebuild the frontend after editing).
- Contributor architecture and gotchas: [`docs/development/architecture-notes.md`](docs/development/architecture-notes.md).
- Testing and local verification: [`docs/content/development/testing.md`](docs/content/development/testing.md)
  and [`docs/toolchain.md`](docs/toolchain.md).
- Python client: [`clients/python/README.md`](clients/python/README.md);
  admin MCP: [`mcp/gateway-admin-mcp/README.md`](mcp/gateway-admin-mcp/README.md).
- Architecture decisions: ecosystem ADRs live only in the `master` hub
  (`docs/decisions/`); this repo keeps product documentation and contributor
  architecture notes rather than repo-local decision records.

## Configuration

Only two environment variables are bootstrap inputs:
`MCP_GATEWAY_DATABASE_URL` (PostgreSQL DSN including the DB password; compose
assembles it from `POSTGRES_USER`/`POSTGRES_PASSWORD`/`POSTGRES_DB`) and
`MCP_GATEWAY_MASTER_KEY` (base64 32-byte key encrypting stored secrets; compose
fails fast when it is unset). There is no `bootstrap.toml`. Every other
setting is stored in Postgres and edited in the admin UI (**Settings**);
`.env` is gitignored and `.env.example` holds generic placeholders only.
See [`docs/content/operations/configuration.md`](docs/content/operations/configuration.md).

## Verification

Run `uv run python tools/verify.py` to execute every CI check locally in CI
order. The service-free gate is:

```bash
uv run ruff check .
uv run ruff format --check .
uv run mypy app
uv run python scripts/check_architecture.py --all
uv run pytest tests/static -q
```

Full e2e tests need Docker, Postgres, and ClickHouse (`docker compose up -d db clickhouse`);
see [`docs/content/development/testing.md`](docs/content/development/testing.md).
Version bookkeeping: `uv run python tools/bump_version.py check`.

## License

MIT — see [LICENSE](LICENSE).
