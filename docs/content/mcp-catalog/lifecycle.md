---
title: "MCP lifecycle"
section: "MCP catalog"
order: 19
---

# MCP lifecycle

Operations for managing MCP server containers after they're created from the
catalog.

## Overview

Each configured MCP has a **desired state** (image, env, mounts, network,
transport) stored in Postgres. The manager reconciles actual state to desired
state:

- On config or catalog change → auto-reconnect (remote changes trigger a reconcile)
- On crash → heartbeat watchdog detects and retries with backoff
- On demand → manual reconnect/pull/test

In a multi-replica deployment, only the replica holding the MCP's 30-second
Postgres runtime lease starts or stops its container. A manual reconnect or
delete on a non-owning replica returns `409`; retry after the lease moves or
route the request to the owner. Agent `tools/call` requests for an MCP owned by
another replica get `503` with `Retry-After: 5` and `X-Gateway-Owner`; the
ownership check is per MCP, not per workspace.

Disabling an MCP stops its container but keeps the persistent data volume, so
re-enabling is non-destructive. Only deleting the MCP removes the volume, and
only the lease owner does so. Shutdown fails closed: if lease state cannot be
read, containers are left for the next owner instead of being torn down.

## Endpoints

| Method | Path | Purpose |
|--------|------|---------|
| `POST` | `/api/admin/mcps/{id}/preflight` | Validate config and image |
| `POST` | `/api/admin/mcps/{id}/test` | Test-connect and list tools |
| `POST` | `/api/admin/mcps/{id}/reconnect` | Force reconciliation |
| `POST` | `/api/admin/mcps/{id}/pull-image` | Pull the image |
| `GET` | `/api/admin/mcps/{id}/container-logs` | Container logs (tail) |
| `GET` | `/api/admin/mcps/{id}/events` | Connection history |

## Preflight

Validates the MCP configuration without starting a container:

- Image exists / can be pulled
- Required env vars are set
- `transport: http` → `container_port` present
- Resource limits are valid

```bash
curl -X POST http://localhost:8001/api/admin/mcps/1/preflight \
  -H "Cookie: mcp_admin_session=..."
```

Response:
```json
{
  "ok": true,
  "diagnostic": { "code": "ok", "message": "preflight passed", ... },
  "executable_path": "/usr/local/bin/docker",
  "started_at": "2026-11-14T12:00:00Z",
  "finished_at": "2026-11-14T12:00:01Z"
}
```

## Test connection

Starts a throwaway container, connects, initializes the MCP session, and lists
tools. The test launch never mounts the MCP's live persistent volume, and every
outcome writes exactly one connection event. Useful for verifying a new MCP
before assigning to agents.

```bash
curl -X POST http://localhost:8001/api/admin/mcps/1/test \
  -H "Cookie: mcp_admin_session=..."
```

Response:
```json
{
  "ok": true,
  "tools": ["fetch", "fetch_batch"],
  "diagnostic": { "code": "ok", "status": "ok", ... }
}
```

## Reconnect

Forces the manager to reconcile this MCP. If enabled, stops the current
container and starts a new one with the latest config. If disabled, stops any
running container.

```bash
curl -X POST http://localhost:8001/api/admin/mcps/1/reconnect \
  -H "Cookie: mcp_admin_session=..."
```

Returns `{"id": 1, "status": "connected"}` (or `connecting`, `disconnected`,
`error`, `disabled`). Returns `409` when another replica currently owns the MCP
runtime; retry shortly.

## Pull image

Forces a fresh pull of the MCP image (overrides `docker_default_pull_policy`
with `pull_policy=always`). Because shipped catalog images are tag-only
(`repo:tag`, no `@sha256` digest), this pulls the movable tag from the
registry — for example the current `:latest` contents — instead of reusing a
local copy. The default `docker_default_pull_policy=missing` still avoids
auto re-pulling on every launch unless set to `always`.

```bash
curl -X POST http://localhost:8001/api/admin/mcps/1/pull-image \
  -H "Cookie: mcp_admin_session=..."
```

## Container logs

```bash
curl "http://localhost:8001/api/admin/mcps/1/container-logs?tail=200" \
  -H "Cookie: mcp_admin_session=..."
```

Returns `{"logs": "..."}`. Max tail is 5000 lines.

## Connection events

```bash
curl http://localhost:8001/api/admin/mcps/1/events \
  -H "Cookie: mcp_admin_session=..."
```

Returns a history of connection attempts with status, timestamps, and
diagnostics.

## Heartbeat watchdog

Enabled by default (`mcp_heartbeat_interval_seconds=15`). The manager
pings each connected MCP. On timeout (`mcp_heartbeat_timeout_seconds=5`),
the connection is marked failed and reconnection is scheduled with capped
exponential backoff and jitter (5 s → 10 s → 20 s → 40 s → 60 s max). Containers
that define a Docker `HEALTHCHECK` also fail over when reported `unhealthy`.

Disable the probe with `mcp_heartbeat_interval_seconds=0`. A transport that
closes is still detected without it: when the downstream read stream ends
(for example a dead stdio child), the connection is marked failed and retried
with the same backoff. Only a server that keeps the stream open while no
longer answering relies on the probe. Every container-runtime CLI
call is bounded by `docker_cli_timeout_seconds` (default 30 s), so a hung daemon
or socket proxy cannot freeze the reconcile loop or admin endpoints.

## Status values

| Status | Meaning |
|--------|---------|
| `registered` | Handle created; connection not started yet |
| `connecting` | Manager is starting the container |
| `connected` | Container running, MCP session healthy |
| `failed` | Container crashed or MCP session failed (retry scheduled) |
| `stopped` | Container stopped deliberately or MCP disabled |
| `disabled` | MCP is disabled in config (no local handle) |

## Identity and renames

Container and data-volume names are derived from workspace + MCP name slugs.
Names that normalize to the same slug (for example `A/B` and `A B`) are rejected
with `409` on create/rename. Renaming an MCP or workspace changes the tool
namespace and container name but keeps the original data volume, so persistent
data follows the MCP.

## See also

- [MCP catalog](index.md) — creating MCPs from catalog
- [Transports](transports.md) — stdio vs http details
- [Operations → Troubleshooting](../operations/troubleshooting.md#mcp-container-issues)