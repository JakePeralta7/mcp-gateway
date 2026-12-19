# Toolchain baseline

mcp-gateway's toolchain trains and pin exceptions live in this one document.
The two tables below are the single source of truth parsed by
`tests/static/test_version_trains.py`: a pin bump updates the workflow,
Dockerfile, compose or package value and this document in the same commit.

## Baseline

| Tool | Baseline | Enforced by |
| --- | --- | --- |
| `Python runtime` | `3.15` | `.github/workflows/backend.yml`, `Dockerfile` |
| `Python floor` | `>=3.14` | `pyproject.toml` `requires-python` |
| `Node runtime` | `26` | `.github/workflows/frontend.yml`, `Dockerfile` |
| `pnpm` | `12.21.0` | `.github/workflows/frontend.yml`, `web/package.json`, `Dockerfile` |
| `PostgreSQL image` | `postgres:18.6-alpine@sha256:9ba53c7d41ea093baf5c1ba635ba5434c4f979880527d49bb7d9237d3193085b` | `.github/workflows/backend.yml`, `compose.yaml` |
| `setup-uv action` | `v10.4.2@36300bab3f61b84e19f32b6bd26b7897f3c7e951` | `.github/workflows/backend.yml` |
| `setup-node action` | `v7.2.0@8fccf151e3ba8038c300f83b40c8fd1e94f9c5ce` | `.github/workflows/frontend.yml` |
| `uv image (Dockerfile)` | `0.13.7` | `Dockerfile` |
| `ruff target` | `py314` | `pyproject.toml` `[tool.ruff]` |

The Python floor intentionally trails the runtime train: `requires-python` is a
compatibility promise for users, not the interpreter CI and the image run, and
ruff tracks the floor (`py314`) rather than the runtime. The PostgreSQL row
records this repository's internally consistent CI-service/compose pin; the
ecosystem-wide image train is owned by the cross-app XAPP-09 baseline.

## Exceptions

| Tool | Pin | Why | Retires when |
| --- | --- | --- | --- |
| `setup-uv action` | `v9.0.0@c771a70e6277c0a99b617c7a806ffedaca235ff9` | Both backend jobs still pin v9.0.0; the canonical ecosystem train is v10.4.2 (cross-app-code-reuse F12). | both backend jobs move to the canonical setup-uv pin |
