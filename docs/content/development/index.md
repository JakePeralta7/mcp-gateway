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
- Tailwind CSS + Radix UI + TanStack Router/Query.
- Shared components live in `web/src/components/ui`.

## Migrations

```bash
uv run alembic revision --autogenerate -m "describe change"
uv run alembic upgrade head
```

The app runs `alembic upgrade head` at startup, serialized by a Postgres
advisory lock. `0001_initial_schema` builds the database from empty;
`0002_groups_and_source_group` is the current head. Add a revision for every
model change.