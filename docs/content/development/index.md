---
title: "Development"
section: "Development"
order: 24
---

# Development

## Requirements

- Python 3.14+ and [uv](https://docs.astral.sh/uv/)
- Node 20+ and [pnpm](https://pnpm.io/) for `web/`
- Docker daemon, Postgres, and ClickHouse for the test suite

## Quick commands

```bash
# Backend
uv sync
uv run uvicorn mcp_gateway.main:app --reload --port 8000
uv run ruff check .
uv run python scripts/check_architecture.py --all
uv run pytest tests/static -q   # no services required
uv run pytest                  # includes the service-bound e2e suite

# Service-free API snapshot consumed by the frontend gates
uv run python scripts/export_openapi.py
uv run python scripts/export_openapi.py --check

# Frontend
cd web
pnpm install
pnpm dev          # Vite on :5173
pnpm typecheck
pnpm check:api
pnpm check:docs
pnpm check:icons
pnpm check:icons:coverage
pnpm check:resources
pnpm check:routes
pnpm check:tokens
pnpm check:contrast
pnpm build        # web/dist
```

The backend is the single entry point. In dev it reverse-proxies everything
except `/api`, `/mcp`, `/healthz`, and `/metrics` to Vite at `127.0.0.1:5173`.

## Key topics

- [Testing](testing.md) — service-free checks, architecture gates, synthetic failure probes,
  and e2e with real Docker, DB/CH
- [Writing docs](writing-docs.md) — Markdown, nav, links, rebuild rules
- [Code conventions](#code-conventions)

Every `check:*` command is a blocking gate in CI. The route, API, docs, icon,
and resource-page registries are described in the [architecture overview](../architecture/index.md#frontend-registries).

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
advisory lock. `0001_initial_schema` is the sole baseline and builds the whole
database from empty. Add a revision for every model change.