# Development

## Requirements

- Python 3.11+ and [uv](https://docs.astral.sh/uv/)
- Node 20+ and [pnpm](https://pnpm.io/) for `web/`
- Docker daemon, Postgres, and ClickHouse for the test suite

## Quick commands

```bash
# Backend
uv sync
uv run uvicorn mcp_gateway.main:app --reload --port 8000
uv run ruff check .
uv run pytest

# Frontend
cd web
pnpm install
pnpm dev          # Vite on :5173
pnpm typecheck
pnpm build        # web/dist
```

The backend is the single entry point. In dev it reverse-proxies everything
except `/api`, `/mcp`, `/healthz`, and `/metrics` to Vite at `127.0.0.1:5173`.

## Key topics

- [Testing](testing.md) — e2e suite with real Docker, DB/CH, single test
- [Writing docs](writing-docs.md) — Markdown, nav, links, rebuild rules
- [Code conventions](#code-conventions)

## Code conventions

### Backend

- Ruff: line length 100, `E,F,I,UP,B` (`B008` ignored).
- Modules start with `from __future__ import annotations`.
- Schema lives in `db/models.py`; sessions, migrations, and group sync in `db/`.

### Frontend

- Strict TypeScript (`noUnusedLocals`, `noUnusedParameters`).
- Tailwind CSS 4 (CSS-first via `@tailwindcss/vite`; `web/src/styles/index.css`
  imports the shared design tokens/theme and registers `@source` for both the
  app and the shared component tree) + Radix UI + TanStack Router/Query.
- Shared UI primitives, layouts, and design tokens come from the
  `ui-components` Git submodule at `web/ui-components` and are imported through
  the `@ui` alias. App-specific pieces stay in `web/src/components`.

### Shared UI submodule

Clone with submodules populated, or initialize them in an existing checkout:

```bash
git clone --recurse-submodules <repo-url>
git submodule update --init --recursive
```

The submodule pins a commit; update it deliberately when the shared library
changes. Docker builds and CI checkouts must include the submodule so Tailwind
can scan its source and Vite can resolve `@ui`.

`web/vite.config.ts` aliases `react`, `react/jsx-runtime`, and `react-dom` to the
gateway’s copies and dedupes shared peer dependencies. Local Storybook work in
the submodule installs its own `node_modules`; without the alias, components
rendered from submodule source use a second React instance and hooks fail.
`.dockerignore` excludes that nested `node_modules` from build contexts.

## Migrations

```bash
uv run alembic revision --autogenerate -m "describe change"
uv run alembic upgrade head
```

The app runs `alembic upgrade head` at startup, serialized by a Postgres
advisory lock. `0001_initial_schema` builds the database from empty;
`0002_groups_and_source_group` adds groups and workspace sharing,
`0003_config_store` adds DB-backed config, `0004_mcp_catalog` adds the catalog,
and `0005_mcp_runtime_leases` is the current head. Add a revision for every
model change.