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
uv run uvicorn app.main:app --reload --port 8000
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
pnpm check:icons:canonical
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
  `@jakeperalta7/ui-components` npm package and are imported through the
  `@ui` alias. App-specific pieces stay in `web/src/components`.

### Shared UI package

`web/package.json` pins `@jakeperalta7/ui-components` exactly (`2.5.2`). It is
published publicly on the npm registry, so installs need no authentication:

```bash
cd web
pnpm install
```

The `@ui` alias resolves to the installed package source under
`web/node_modules/@jakeperalta7/ui-components/src`, and Tailwind scans that
same tree. Update the pin deliberately when the shared library changes; the
lockfile records the resolved artifact.

The separate `web/icons` submodule (Icons repo) still needs populating in a
fresh clone:

```bash
git clone --recurse-submodules <repo-url>
# or, in an existing checkout:
git submodule update --init web/icons
```

Docker builds and CI checkouts must include `web/icons` so the shared icon
plugin can read the SVGs.

`web/vite.config.ts` aliases `react`, `react/jsx-runtime`, and `react-dom` to the
gateway’s copies and dedupes shared peer dependencies, so the compiled
ui-components source cannot load a second React instance.

## Migrations

```bash
uv run alembic revision --autogenerate -m "describe change"
uv run alembic upgrade head
```

The app runs `alembic upgrade head` at startup, serialized by a Postgres
advisory lock. `0001_initial_schema` is the sole baseline and builds the whole
database from empty. Add a revision for every model change.