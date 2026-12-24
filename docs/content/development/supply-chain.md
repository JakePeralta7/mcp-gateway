---
title: "Supply-chain pinning"
section: "Development"
order: 28
---

# Supply-chain pinning

Everything pulled at build, deploy, or runtime is pinned to an immutable
digest or lockfile entry. Floating tags (`:latest`) are reserved for the
low-privilege catalog MCPs listed below; bumping a pin is always a
deliberate, reviewable change.

## What is pinned where

| Surface | Pin | Where |
| --- | --- | --- |
| Postgres, ClickHouse, socket-proxy | `image:tag@sha256:…` | `compose.yaml` |
| Node, Python, uv, Docker CLI build bases | `image:tag@sha256:…` | `docker/app.Dockerfile`, `docker/gateway-admin-mcp.Dockerfile` |
| GitHub Actions | full commit SHA + `# vX.Y.Z` comment | `.github/workflows/` |
| Python deps | `uv.lock` + `<next-major` caps in `pyproject.toml` | repo root |
| Web deps | `pnpm-lock.yaml` (`--frozen-lockfile` everywhere) | `web/` |
| Catalog MCPs | `image:tag@sha256:…` (`:latest` only via test allowlist) | `catalog_data/*.yaml` |
| Outbound HTTP responses | 16 MiB decoded-size cap | `security/http_response_limit.py` |

All 17 shipped catalog entries are digest-pinned. The high-privilege
entries (**github, truenas, s3, clickhouse, forgejo, poznote** — the ones
carrying cloud/NAS/database credentials or write/delete power) were pinned
first; T21a extended the same rule to every entry: each `image:` carries an
explicit tag plus `@sha256:<digest>`, enforced by
`tests/static/test_catalog_hardening.py`. Entries whose upstream track is
`:latest` (or that shipped untagged, so implicitly `:latest`) keep that
track only via the test's explicit floating-latest allowlist, each with a
reason; `clickhouse` and `github` pin version tags. Changing a
catalog `image:` string shifts its seed hash, so existing database rows
are flagged as drifted on the next seed — expected, and how the new pin
propagates.

## Fetching a digest

Never invent or copy a digest from memory. Resolve it live:

```bash
docker buildx imagetools inspect <image>:<tag>   # prints the index Digest:
docker pull <image>:<tag>                          # then cross-check:
docker image inspect <image>:<tag> --format '{{json .RepoDigests}}'
```

The two must agree. Record the date and source in the YAML/Compose comment
next to the pin.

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
- **GitHub catalog entry**: the official `ghcr.io/github/github-mcp-server`
  was evaluated as a replacement for the archived `mcp/github`, but it
  renames/removes 9 of 26 tool names (`create_issue` → `issue_write`,
  `get_pull_request*` → `pull_request_read`, …). Because RBAC/HITL policies
  are keyed by tool name, the rename must be migrated deliberately before
  switching; until then `mcp/github` stays, digest-pinned.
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
`pinDigests` for GitHub Actions and Docker images, and a custom regex
manager for the six catalog digests.

CI runs Google's OSV-Scanner action (SHA-pinned) against `uv.lock` and
the web lockfiles on every push/PR (`backend.yml`, `osv` job).
