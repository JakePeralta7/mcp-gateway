---
title: "Supply-chain pinning"
section: "Development"
order: 28
---

# Supply-chain pinning

Infrastructure pulled at build, deploy, or runtime is pinned to an
immutable digest or lockfile entry; bumping a pin is always a deliberate,
reviewable change. Shipped catalog MCP images are the deliberate exception:
their `image:` references are tag-only (`repo:tag`, no `@sha256` digest) so
the **Pull image** action can fetch the movable tag fresh.

## What is pinned where

| Surface | Pin | Where |
| --- | --- | --- |
| Postgres, ClickHouse, socket-proxy | `image:tag@sha256:…` | `compose.yaml` |
| Node, Python, uv, Docker CLI build bases | `image:tag@sha256:…` | `docker/app.Dockerfile`, `docker/gateway-admin-mcp.Dockerfile` |
| GitHub Actions | full commit SHA + `# vX.Y.Z` comment | `.github/workflows/` |
| Python deps | `uv.lock` + `<next-major` caps in `pyproject.toml` | repo root |
| Web deps | `pnpm-lock.yaml` (`--frozen-lockfile` everywhere) | `web/` |
| Catalog MCPs | explicit tag, tag-only (`image:tag`, no `@sha256` digest) | `catalog_data/*.yaml` |
| Outbound HTTP responses | 16 MiB decoded-size cap | `security/http_response_limit.py` |

All shipped catalog entries carry an explicit tag and no digest pin,
enforced by `tests/static/test_catalog_hardening.py`. `clickhouse` and
`github` pin version tags; the rest stay on their upstream `:latest` track.
Because the references are tag-only, **Pull image** (which forces
`pull_policy=always`) pulls the current tag from the registry; the default
`docker_default_pull_policy=missing` still avoids re-pulling on every
launch unless set to `always`. Changing a catalog `image:` string shifts
its seed hash, so existing database rows are flagged as drifted on the next
seed — expected, and how the new reference propagates.

## Fetching a digest

For infrastructure image pins (Compose services and Dockerfile bases), never
invent or copy a digest from memory. Resolve it live:

```bash
docker buildx imagetools inspect <image>:<tag>   # prints the index Digest:
docker pull <image>:<tag>                          # then cross-check:
docker image inspect <image>:<tag> --format '{{json .RepoDigests}}'
```

The two must agree. Record the date and source in the Compose/Dockerfile
comment next to the pin. Shipped catalog YAML entries are tag-only and carry
no digest pin, so this does not apply to `catalog_data/*.yaml`.

## Bumping rules

- **ClickHouse** is pinned to an exact patch (`26.11.18.10` at pin time).
  Upgrading an existing `chdata` volume is one-way: bump deliberately,
  then verify the server boots against the volume and audit queries work
  before merging.
- **socket-proxy** is pinned to the upstream `lts` track (which `latest`
  tracked at pin time). The `3.4` feature track exists; switching tracks
  is an upgrade decision, not a digest refresh.
- **Docker CLI** in the runtime image is pinned to an explicit version
  (`29.10.1-cli`) matching the supported daemon version — not floating
  `docker:cli`.
- **Catalog version tags (ClickHouse MCP, GitHub MCP)**: `clickhouse`
  (`ghcr.io/jakeperalta7/clickhouse-mcp:0.1.0`) and `github`
  (`ghcr.io/github/github-mcp-server:v2.3.0`) are tag-only references with no
  Renovate manager, so their version tags are bumped manually in
  `catalog_data/*.yaml` (then re-verify the ClickHouse MCP or GitHub MCP
  tools/toolsets and update the static tests). Other catalog entries stay on
  their upstream `:latest` track.
- **GitHub catalog entry**: shipped on the official
  `ghcr.io/github/github-mcp-server:v2.3.0` tag-only reference. The rename
  from the archived `mcp/github` image (`create_issue` → `issue_write`,
  `get_pull_request*` → `pull_request_read`, …) was migrated deliberately
  because RBAC/HITL policies are keyed by tool name; the explicit
  `GITHUB_TOOLSETS` list is pinned in `catalog_data/github.yaml`.
- **Python**: direct dependencies carry `<next-major` caps. FastMCP is
  capped `<5` because the gateway uses its private APIs (`_mcp_server`
  swap, `http_app` kwargs, search-transform internals), guarded by the
  contract tests in `tests/static/test_tool_search.py` — re-validate them
  before raising the cap. OpenTelemetry packages move in lockstep.
- **httpx** has no OSV advisory for unbounded decompression, so the
  gateway caps decoded response bytes itself (16 MiB) on the MCP HTTP
  client and webhook transport; webhooks additionally never read the
  response body at all.

## Automation

`.github/renovate.json` is the dependency-update configuration (the
Renovate app itself is enabled in repository settings, outside this
repo): grouped pip updates (fastmcp + fastmcp-slim + mcp together, never
`fastmcp>=5`; OpenTelemetry lockstep), npm for `web/` (including the
`@jakeperalta7/ui-components` package) and the `Icons` submodule,
`pinDigests` for GitHub Actions and Docker images.

CI runs Google's OSV-Scanner action (SHA-pinned) against `uv.lock` and
the web lockfiles on every push/PR (`backend.yml`, `osv` job).
