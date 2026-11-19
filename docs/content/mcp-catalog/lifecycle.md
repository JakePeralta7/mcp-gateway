# MCP lifecycle

Operations for managing MCP server containers after they're created from the
catalog.

## Overview

Each configured MCP has a **desired state** (image, env, mounts, network,
transport) stored in Postgres. The manager reconciles actual state to desired
state:

- On config change → auto-reconnect
- On crash → heartbeat watchdog detects and retries with backoff
- On demand → manual reconnect/pull/test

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

Starts the container, connects, initializes the MCP session, and lists tools.
Useful for verifying a new MCP before assigning to agents.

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
`error`, `disabled`).

## Pull image

Forces a fresh pull of the MCP image (overrides `GATEWAY_DOCKER_DEFAULT_PULL_POLICY`).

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

Enabled by default (`GATEWAY_MCP_HEARTBEAT_INTERVAL_SECONDS=15`). The manager
pings each connected MCP. On timeout (`GATEWAY_MCP_HEARTBEAT_TIMEOUT_SECONDS=5`),
the connection is marked failed and reconnection is scheduled with exponential
backoff.

Disable with `GATEWAY_MCP_HEARTBEAT_INTERVAL_SECONDS=0`.

## Status values

| Status | Meaning |
|--------|---------|
| `connecting` | Manager is starting the container |
| `connected` | Container running, MCP session healthy |
| `disconnected` | Container stopped gracefully |
| `error` | Container crashed or MCP session failed |
| `disabled` | MCP is disabled in config |

## See also

- [MCP catalog](index.md) — creating MCPs from catalog
- [Transports](transports.md) — stdio vs http details
- [Operations → Troubleshooting](../operations/troubleshooting.md#mcp-container-issues)