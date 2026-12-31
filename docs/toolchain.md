# Toolchain baseline

mcp-gateway's toolchain trains and pin exceptions live in this one document.
The two tables below are the single source of truth parsed by
`tests/static/test_version_trains.py`: a pin bump updates the workflow,
`docker/app.Dockerfile`, compose or package value and this document in the
same commit.

## Baseline

| Tool | Baseline | Enforced by |
| --- | --- | --- |
| `Python runtime` | `3.15` | `.github/workflows/backend.yml`, `docker/app.Dockerfile` |
| `Python floor` | `>=3.14` | `pyproject.toml` `requires-python` |
| `Node runtime` | `26` | `.github/workflows/frontend.yml`, `docker/app.Dockerfile` |
| `pnpm` | `12.21.0` | `.github/workflows/frontend.yml`, `web/package.json`, `docker/app.Dockerfile` |
| `PostgreSQL image` | `postgres:19-alpine@sha256:6b82e2d3451fb17269ec8993e3aaad8e02f8d729c8c207a0a3cb83a3e938b6b8` | `.github/workflows/backend.yml`, `compose.yaml` |
| `setup-uv action` | `v10.4.2@36300bab3f61b84e19f32b6bd26b7897f3c7e951` | `.github/workflows/backend.yml` |
| `setup-node action` | `v7.2.0@8fccf151e3ba8038c300f83b40c8fd1e94f9c5ce` | `.github/workflows/frontend.yml` |
| `uv image (Dockerfile)` | `0.13.7` | `docker/app.Dockerfile` |
| `ruff target` | `py314` | `pyproject.toml` `[tool.ruff]` |

The standalone Python client (`clients/python`, hub ADR 0012/0022) is an
independent uv project with its own `uv.lock`, its own Python floor
(`>=3.14`) and its own pinned dev toolchain (including the exact
`quoin-devtools==0.1.0` pin for its codegen/contract/wheel scripts);
Dependabot's `/clients/python` entry and the client CI job track them, so the
rows above describe the app only.

The admin MCP (`mcp/gateway-admin-mcp`, hub ADR 0022) is the same kind of
independent uv project (own `uv.lock`, `>=3.14` floor, own pinned dev
toolchain; its image is `docker/gateway-admin-mcp.Dockerfile`, sharing the
base digests with `docker/app.Dockerfile`); Dependabot's
`/mcp/gateway-admin-mcp` uv entry, `/docker` image entry and its CI job track
them.

The Python floor intentionally trails the runtime train: `requires-python` is a
compatibility promise for users, not the interpreter CI and the image run, and
ruff tracks the floor (`py314`) rather than the runtime. The PostgreSQL row
records this repository's internally consistent CI-service/compose pin; the
ecosystem-wide image train is owned by the cross-app XAPP-09 baseline.

## Exceptions

| Tool | Pin | Why | Retires when |
| --- | --- | --- | --- |

## Dependency updates and notes

The `## Exceptions` table above is the source of truth for exception entries;
the notes here cover dependency-update configuration and context only.

Dependency updates use the Renovate groups in `.github/renovate.json` and the
Dependabot entries in `.github/dependabot.yml` (one per manifest/lockfile
directory plus `/docker` for both root-context Dockerfiles).

The Python floor and independent-project context are described above. Image
base, uv and Docker-CLI digests are pinned directly in the `docker/*.Dockerfile`
files and updated together with this ledger.
