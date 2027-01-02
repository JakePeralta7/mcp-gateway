# AGENTS.md

## Purpose

mcp-gateway is a standalone FastAPI proxy between AI agents and downstream MCP
tools: RBAC, tool cache, ClickHouse audit, HITL approvals, an admin REST API,
and an admin web UI. Agents use per-agent Streamable HTTP endpoints
(`/mcp/{agent_guid}`); admins use the SPA and `/api`. Sibling products are
integrated only over public contracts (hub ADR 0011), and repository layout
follows the ecosystem checklist (hub ADR 0029).

## Repository layout

| Path | Purpose |
| --- | --- |
| `app/` | Deployable backend package (flat `app`, Python 3.14+, uv): `main.py`, `api/`, `audit/`, `auth/`, `db/`, `mcps/`, `middleware/`, `proxy/`, `security/`, `skills/`, `mcps/catalog_data/*.yaml` |
| `web/` | React 19 + Vite admin SPA and in-app docs renderer (pnpm); see `web/AGENTS.md` |
| `clients/python/` | Independently released `mcp-gateway-client` library (`src/mcp_gateway_client/` + `py.typed`); own README/AGENTS/CHANGELOG/uv.lock |
| `mcp/gateway-admin-mcp/` | Independently released stdio admin MCP server (`src/gateway_admin_mcp/` + `py.typed`); own README/AGENTS/CHANGELOG/uv.lock |
| `contracts/` | Canonical public API contract `openapi-v1.json` and operation-ID ratchet `operation-ids.json` |
| `alembic/` + `alembic.ini` | Schema migrations (app runs upgrade on startup); `0001_initial_schema` is the immutable baseline |
| `docs/` | Longer docs: user docs in `docs/content/` (served at `/docs`), contributor notes in `docs/development/architecture-notes.md`, pin ledger `docs/toolchain.md` (ecosystem ADRs live only in the master hub) |
| `tests/` | Repo-wide and service-bound tests (`tests/static/`, `tests/e2e/`) outside app source |
| `scripts/` | Service-free architecture/export gates (`check_architecture.py`, `export_openapi.py`, `export_public_api.py`, `migration_lint.py`) |
| `tools/` | CI-wired tooling: `verify.py` (canonical local verifier), `bump_version.py` |
| `docker/` | Root-context images `app.Dockerfile` and `gateway-admin-mcp.Dockerfile` with matching `<name>.dockerignore` files, plus `postgres/init/` and `egress-proxy/squid.conf` runtime assets |
| `compose.yaml` | Canonical deployment entrypoint (gateway, Postgres, ClickHouse, socket-proxy, egress-proxy); `.env.example` documents bootstrap inputs |
| `.github/` | CI (`backend.yml`, `frontend.yml`), release/publish workflows, Dependabot/Renovate, CODEOWNERS |

Entrypoints: backend `uvicorn app.main:app` (container command on port 80);
bootstrap/operator CLI `python -m app.bootstrap` / `python -m app.cli`; frontend
`pnpm build` → `web/dist` served by the backend; Python client package
`mcp_gateway_client`; admin MCP `python -m gateway_admin_mcp`.

## Commands

Run from the repository root unless noted. `uv run python tools/verify.py` runs
every CI command in CI order (canonical local verifier). Pre-commit hooks are
deliberately not used; CI runs the same gates on every push/PR (reusable
workflows gate release/publish).

- Dependencies: `uv sync --frozen` (lockfile `uv.lock` must stay committed).
- Backend dev: `uv run uvicorn app.main:app --reload --port 8000` (UI `http://127.0.0.1:8000`, Vite `:5173`).
- Lint/format/types: `uv run ruff check .`, `uv run ruff format --check .`, `uv run mypy app`.
- Architecture/static tests: `uv run python scripts/check_architecture.py --all` (service-free), `uv run pytest tests/static -q`.
- Suite-health ratchets (hub ADR 0023): `uv run python scripts/check_suite_health.py --check` (also run by `tests/static`); policy, baseline, thresholds, critical-module mutation floors and registers live in `docs/development/suite-health.md` and `docs/development/suite-health.json`.
- Tests: `uv run pytest` (full suite; e2e needs Docker, Postgres, ClickHouse — see Tests), `uv run pytest tests/e2e/test_migrations.py -q`, single test `uv run pytest tests/e2e/test_mcp_endpoint.py::test_initialize_and_tools_list`.
- Migrations: `uv run alembic revision --autogenerate -m "describe change"` (never edit applied revisions).
- API artifacts: `uv run python scripts/export_openapi.py` regenerate / `--check` verify; public contract: `uv run python scripts/export_public_api.py` (`contracts/openapi-v1.json`, `contracts/operation-ids.json`).
- Version: `uv run python tools/bump_version.py check`; bump `uv run python tools/bump_version.py <X.Y.Z|major|minor|patch>`.
- Stack/image: `docker compose up -d --build` (host UI `:8001`); production uses explicit `docker compose -f compose.yaml up -d --build` (no auto-loaded override); app image `docker build -f docker/app.Dockerfile -t mcp-gateway:local .`.
- Independent projects (run commands from their directories; gates in their own `AGENTS.md`): `clients/python/` (`uv`, `mcp-gateway-client`), `mcp/gateway-admin-mcp/` (stdio admin MCP; `uv build`), `web/` (pnpm; all `check:*`, build, bundle gates in `web/AGENTS.md`).

## Tests

- `tests/static/` is service-free (architecture, registry, contract, unit
  gates); CI runs it with Ruff, mypy `app`, and `check_architecture.py --all`.
- `tests/e2e/` runs the **real `DockerContainerRuntime`** and needs a Docker
  daemon plus Postgres and ClickHouse (`docker compose up -d db clickhouse`);
  there is no fake runtime. CI provisions digest-pinned Postgres/ClickHouse
  service containers and runs the visible gating matrix
  (`auth`/`security`/`rbac`/`hitl`/`ha`/`audit`/`catalog`) on push/PR/release,
  plus a dedicated fail-closed `backup-restore` job (PG19 service +
  `postgresql-client-19`) that runs `tests/e2e/test_backup.py`'s real
  `pg_dump`→`pg_restore` round-trip; the nightly schedule and manual dispatch
  run the rest of the full `tests/e2e` tree (see
  `docs/content/development/testing.md`). `conftest.py` sets
  `MCP_GATEWAY_DATABASE_URL` (test DSN) and `MCP_GATEWAY_MASTER_KEY` (fixed
  test key); `fresh_db` is not autouse.
  The e2e test DSN is normalized to `postgresql+asyncpg` and guarded by the
  exact-pinned `quoin-devtools`: the database name must end in `_test` unless
  `GATEWAY_TEST_ALLOW_DESTRUCTIVE=1` explicitly acknowledges destruction.
- Keep migrations in sync with the ORM models (`tests/e2e/test_migrations.py`
  checks drift and heads). Test DSNs/defaults, fixture rules, and fast
  dependency-upgrade validation live in `docs/content/development/testing.md`.

## Conventions

- Ruff: line length 100, target py314, rules `E,F,I,UP,B,BLE,ASYNC` (`B008`
  ignored; root `pyproject.toml`). Modules use `from __future__ import
  annotations`; `app/` is the single deployable package root imported as `app.*`.
- Configuration: only two bootstrap env vars exist,
  `MCP_GATEWAY_DATABASE_URL` and `MCP_GATEWAY_MASTER_KEY` (generate with
  `python -m app.bootstrap --generate`, rotate with `MCP_GATEWAY_NEW_MASTER_KEY`
  + `--rewrap`, never keys in argv). Every other setting is UI-owned in
  Postgres (ADR 0009/0025); `.env` is gitignored and `.env.example` holds
  generic placeholders only. Never print/copy secrets; see
  `docs/content/operations/configuration.md`.
- Detailed architecture, HA/observability, auth, catalog, frontend registry,
  secret-handling, documented deviations/exceptions, and docs gotchas live in
  `docs/development/architecture-notes.md`. Keep `docs/content/` and that file
  current in the same change as the code.
- Frontend conventions, shared `@jakeperalta7/ui-components` pin, registry
  gates, and the `web/icons` submodule exception are in `web/AGENTS.md` and
  `docs/development/architecture-notes.md`.
- Generated sources are never hand-edited: export with the matching script,
  then verify with `--check` / `scripts/check_architecture.py --api`.
- One repo per standalone product; integrate only at the edge over public
  contracts; record cross-repo edges in the hub `repos.yaml` (ADR 0011).
- Architecture decisions: ecosystem ADRs live only in the master hub
  (`docs/decisions/`), not in this repo. Keep gateway-specific implementation
  details in `docs/content/` and `docs/development/architecture-notes.md`.
- Paths/text: repo-relative paths only (no absolute host paths), UTF-8 without
  BOM, LF line endings (`web/**` and scripts forced LF in `.gitattributes`).

## Toolchain baseline and exceptions

Ecosystem baseline: hub `docs/toolchain-baseline.md`; repo pin ledger,
dependency-update configuration, and exceptions (Python floor `>=3.14` vs
CI/image runtime 3.15, image digests): `docs/toolchain.md` (parsed by
`tests/static/test_version_trains.py`).
