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
| `docs/` | Longer docs: user docs in `docs/content/` (served at `/docs`), contributor notes in `docs/development/architecture-notes.md`, pin ledger `docs/toolchain.md`, local decision records `docs/decisions/` |
| `tests/` | Repo-wide and service-bound tests (`tests/static/`, `tests/e2e/`) outside app source |
| `scripts/` | Service-free architecture/export gates (`check_architecture.py`, `export_openapi.py`, `export_public_api.py`, `migration_lint.py`) and architecture checks |
| `tools/` | CI-wired tooling: `verify.py` (canonical local verifier), `bump_version.py` |
| `docker/` | Root-context images `app.Dockerfile` and `gateway-admin-mcp.Dockerfile` with matching `<name>.dockerignore` files, plus `postgres/init/` and `egress-proxy/squid.conf` runtime assets |
| `compose.yaml` | Canonical deployment entrypoint (gateway, Postgres, ClickHouse, socket-proxy, egress-proxy); `.env.example` documents bootstrap inputs |
| `.github/` | CI (`backend.yml`, `frontend.yml`), release/publish workflows, Dependabot/Renovate, CODEOWNERS |

Entrypoints: backend `uvicorn app.main:app` (container command on port 80);
bootstrap/operator CLI `python -m app.bootstrap` / `python -m app.cli`; frontend
`pnpm build` → `web/dist` served by the backend; Python client package
`mcp_gateway_client`; admin MCP `python -m gateway_admin_mcp`.

## Commands

Run from the repository root unless noted. `uv run python tools/verify.py`
runs every CI command in CI order; it is the canonical local verifier.

- Dependencies: `uv sync --frozen` (lockfile `uv.lock` must stay committed).
- Backend dev: `uv run uvicorn app.main:app --reload --port 8000` (UI on `http://127.0.0.1:8000`, Vite on `:5173`).
- Lint: `uv run ruff check .`; format check: `uv run ruff format --check .`.
- Typecheck (backend): `uv run mypy app`.
- Architecture checks: `uv run python scripts/check_architecture.py --all` (service-free).
- Service-free tests: `uv run pytest tests/static -q`.
- Full test suite: `uv run pytest` (includes `tests/e2e/`, which requires Docker, Postgres, and ClickHouse; see Tests below).
- Migration tests: `uv run pytest tests/e2e/test_migrations.py -q`.
- Single test: `uv run pytest tests/e2e/test_mcp_endpoint.py::test_initialize_and_tools_list`.
- Migration revision: `uv run alembic revision --autogenerate -m "describe change"` (never edit applied revisions).
- Web API snapshot: `uv run python scripts/export_openapi.py` (regenerate), `--check` (verify).
- Public contract: `uv run python scripts/export_public_api.py` (regenerate `contracts/openapi-v1.json` + `contracts/operation-ids.json`).
- Version bookkeeping: `uv run python tools/bump_version.py check`; bump with `uv run python tools/bump_version.py <X.Y.Z|major|minor|patch>`.
- Full stack: `docker compose up -d --build` (host UI `:8001`); explicit production invocation `docker compose -f compose.yaml up -d --build` (no auto-loaded override file is used).
- App image: `docker build -f docker/app.Dockerfile -t mcp-gateway:local .`.
- Python client (`clients/python/`, independent uv project): `cd clients/python && uv sync --frozen --group dev`, `uv run ruff check .`, `uv run ruff format --check .`, `uv run mypy src`, `uv run lint-imports`, `uv run pytest -q`, `uv run python scripts/generate_models.py --check`, `uv run python scripts/check_openapi_contract.py`, `uv build --no-sources`.
- Admin MCP (`mcp/gateway-admin-mcp/`, independent uv project): `cd mcp/gateway-admin-mcp && uv sync --frozen --group dev`, `uv run ruff check .`, `uv run ruff format --check .`, `uv run mypy src`, `uv run pytest -q`, `uv build`; image `docker build -f docker/gateway-admin-mcp.Dockerfile -t mcp-gateway-admin-mcp:dev .`.
- Frontend (`web/`, pnpm): `pnpm install`, `pnpm dev`, `pnpm typecheck`, `pnpm lint`, `pnpm test`, `pnpm build`, `pnpm check:bundle`, `pnpm check:api`, `pnpm check:docs`, `pnpm check:icons`, `pnpm check:icons:canonical`, `pnpm check:icons:coverage`, `pnpm check:resources`, `pnpm check:routes`, `pnpm check:tokens`, `pnpm check:contrast` (details in `web/AGENTS.md`).
- Pre-commit hooks are deliberately not used; CI runs the same gates on every push/PR (and the reusable backend/frontend workflows gate release/publish).

## Tests

- `tests/static/` is service-free and holds architecture, registry, contract,
  and unit gates; CI runs it with Ruff, mypy `app`, and
  `scripts/check_architecture.py --all`.
- `tests/e2e/` runs the **real `DockerContainerRuntime`** and needs a Docker
  daemon plus Postgres and ClickHouse (`docker compose up -d db clickhouse`).
  There is no fake runtime. Test DB DSN: `GATEWAY_TEST_DATABASE_URL`, default
  `postgresql+asyncpg://gateway:gateway@127.0.0.1:5433/gateway_test`; test
  ClickHouse: `GATEWAY_TEST_CLICKHOUSE_URL`, default `http://127.0.0.1:8123`,
  database `gateway_test`.
- `conftest.py` sets `MCP_GATEWAY_DATABASE_URL` (test DSN) and
  `MCP_GATEWAY_MASTER_KEY` (fixed test key). `fresh_db` is not autouse; tests
  that use the DB without the app request it directly. Keep migrations in sync
  with the ORM models (`tests/e2e/test_migrations.py` checks drift and heads).
- Fast dependency-upgrade validation and test-infrastructure details live in
  `docs/content/development/testing.md`.

## Conventions

- Ruff: line length 100, target py314, rules `E,F,I,UP,B,BLE,ASYNC` (`B008`
  ignored; root config in `pyproject.toml`). Modules use
  `from __future__ import annotations`. `app/` is the single deployable package
  root; import as `app.*` (`clients/python` and `mcp/gateway-admin-mcp` keep
  their own `src/<package>/` + `py.typed` layouts).
- Configuration: only two bootstrap env vars exist,
  `MCP_GATEWAY_DATABASE_URL` and `MCP_GATEWAY_MASTER_KEY` (generate with
  `python -m app.bootstrap --generate`, rotate with
  `MCP_GATEWAY_NEW_MASTER_KEY` + `--rewrap`, never keys in argv). Every other
  setting is UI-owned in Postgres (ADR 0009/0025); `.env` is gitignored and
  `.env.example` holds generic placeholders only.
- Detailed architecture, HA/observability, auth, catalog, frontend registry,
  and docs gotchas live in `docs/development/architecture-notes.md`. Keep
  `docs/content/` and that file current in the same change as the code.
- Frontend conventions, shared `@jakeperalta7/ui-components` pin, registry
  gates, and the `web/icons` submodule exception are in `web/AGENTS.md` and
  `docs/development/architecture-notes.md`.
- Generated sources are never hand-edited: export with the matching script,
  then verify with `--check` / `scripts/check_architecture.py --api`.
- One repo per standalone product; integrate only at the edge over public
  contracts; record cross-repo edges in the hub `repos.yaml` (ADR 0011).
- Verified path and text conventions: repo-relative paths only (no absolute
  host paths), UTF-8 without BOM, LF line endings (`web/**` and scripts forced
  LF in `.gitattributes`).

## Documented deviations and exceptions

- `web/icons` remains a Git submodule (Icons repo, pinned in `.gitmodules`)
  rather than a copied asset; Docker/CI checkouts populate it.
- `app/` is a flat deployable package (module name `app`) rather than
  `src/<package>/`; `clients/python` and `mcp/gateway-admin-mcp` are the
  publishable `src/<package>/` + `py.typed` projects and keep independent
  manifests/lockfiles/tests/CHANGELOGs.
- `contracts/openapi-v1.json` is the canonical public API contract;
  `web/src/api/openapi.json` + `web/src/api/generated/operations.json` are the
  generated internal admin-UI snapshot (not a second public contract).
- `requirements.lock` is a generated CI/verification artifact and stays
  gitignored (never committed); `uv.lock` per uv project is the committed lock.

## Toolchain baseline and exceptions

The ecosystem baseline is in the hub's `docs/toolchain-baseline.md`; this
repo's pin ledger is `docs/toolchain.md`, parsed by
`tests/static/test_version_trains.py`. Dependency updates use the Renovate
groups in `.github/renovate.json` and Dependabot entries in
`.github/dependabot.yml` (one per manifest/lockfile directory plus `/docker`
for both root-context Dockerfiles).

Repo exceptions:

- `Python floor`: `requires-python = ">=3.14"` while CI and the image run
  3.15; the floor is a compatibility promise, not the runtime.
- Image base/uv/Docker-CLI digests are per-app pins recorded in
  `docs/toolchain.md` and shared by both `docker/*.Dockerfile` files.
