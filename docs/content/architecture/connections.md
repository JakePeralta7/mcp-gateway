---
title: "Connections"
section: "Architecture"
order: 5
---

# Connections

How the gateway connects to MCP servers inside containers.

## Connection template

`mcps/connection.py` implements a Template Method for connections:

```
preflight → ensure image → open transport → negotiate era → list tools
```

`McpConnection.connect()` is an async context manager. Subclasses only
implement `_open_transport()`:

- `StdioMcpConnection` — runs the container as a child process and speaks
  JSON-RPC over stdin/stdout.
- `HttpMcpConnection` — starts the container detached and dials it over
  Streamable HTTP.

The transport and the MCP `ClientSession` are entered and exited in the same
task inside one `async with`; the session must be entered as a context manager
for its receive loop to start.

## Protocol eras (downstream negotiation)

Every connect probes the modern era first and falls back to the legacy
handshake on the same session:

- **Modern** (spec `2026-07-28`): the client sends `server/discover`; the
  server replies with its `supportedVersions` and capabilities. There is no
  session and no `initialize`/`ping`. Afterwards every request carries its
  protocol version per-request (`_meta` over stdio; `Mcp-Protocol-Version`,
  `Mcp-Method` and, for name-bearing methods such as `tools/call`,
  `Mcp-Name` headers over HTTP). The SDK stamps all of this once
  `ClientSession.discover()` adopts the result.
- **Legacy** (`<=2025-11-25`): `server/discover` is rejected (typically
  method-not-found) and the same session runs the `initialize` handshake
  unchanged.

The negotiated era and protocol version are stored on the MCP handle
(`era`, `protocol_version`, also surfaced in the admin status payload) and
are re-probed on every reconnect, so an MCP whose image switched eras after
a `:latest` bump is picked up by its next connect; dual-era servers are
taken as modern. Liveness follows the era: legacy handles are `ping`ed by
the watchdog, modern handles are re-probed with `server/discover` instead
(the modern era removed `ping`).

## stdio transport (default)

The gateway runs the container as a child process (`docker run -i --rm ...`)
and speaks MCP over stdin/stdout. This is the default and works for most
servers.

- Container lifecycle: the gateway starts/stops the process with the connection
- No published ports needed
- The container launches with `--network none` by default, so it cannot reach
  the host, other containers, or the internet. A catalog entry that needs
  outbound access (a web fetch/search server, or one dialling an
  operator-configured LAN/internet endpoint) opts into exactly one tier:
  `network: egress` joins the open egress network the app is not attached
  to (T24a NAT, outbound only, no app peering); `network: proxied` joins
  the internal proxied network (T24b, no NAT) whose only outbound path is
  the allowlisting `egress-proxy` service, with `HTTP_PROXY`/`HTTPS_PROXY`
  injected into the container env at launch (operator-set proxy vars are
  overridden with a warning); naming `<mcp_gateway_network>` joins the
  gateway tier shared with the app (app-reachable or unknown-need entries;
  the backward-compatible default). Tier networks are created on demand
  (`ensure_network`); the proxied network is created `--internal` so the
  runtime-created form matches the compose declaration.
  `disable_network: true` remains an explicit opt-out. Legacy launch
  snapshots naming `bridge`/`host` are clamped to `none` at launch and
  can never widen into a different tier.

## http transport

The container runs its own HTTP MCP server, and the gateway dials it as a
client. Declared in the catalog with `transport: http` and `container_port`.

### Address modes (`mcp_http_address_mode`)

| Mode | Behavior | Use when |
|------|----------|----------|
| `auto` (default) | `network` if gateway is containerized, else `published` | Most deployments |
| `network` | Address as `http://<container-name>:<port>` | Gateway in Docker, MCPs on same network |
| `published` | Address as `http://127.0.0.1:<published-port>` | Gateway on host, MCPs in Docker |

### Network

HTTP entries join the gateway tier (`mcp_gateway_network`, default
`mcp-gateway-net`). The gateway and HTTP MCPs share that network so they
can resolve each other by container name; http entries cannot use
either egress tier because the app is not attached to them.

### Environment delivery (`mcp_env_delivery`)

| Mode | Behavior |
|------|----------|
| `env_file` | Write a private `0600` file in `mcp_env_dir` and pass `--env-file`; secrets never appear in `docker run` argv |
| `argv` | Pass `--env KEY=VALUE` (readable from process list) |
| `auto` (default) | Use `env_file` when `mcp_env_dir` is usable or the daemon shares the process filesystem; otherwise fall back to `argv` |

The shipped Compose stack bind-mounts the same absolute path
(`/var/lib/mcp-gateway/env`) into the app and sets `mcp_env_dir` to it, so the
Docker daemon can read env files even though the gateway is containerized.
Existing deployments that keep `mcp_env_delivery=auto` also pick this up via the
default `mcp_env_dir`; set `mcp_env_dir=""` to restore temp-file/argv auto-detection.

## Resource limits (enabled by default)

| Setting | Default | Purpose |
|---------|---------|---------|
| `mcp_memory_limit_mb` | 512 | Per-MCP memory limit |
| `mcp_cpus_limit` | 1.0 | Per-MCP CPU limit |
| `mcp_pids_limit` | 256 | Per-MCP PID limit (prevents fork bombs) |

Containers are also hardened:
- `--cap-drop=ALL`
- `--security-opt no-new-privileges`
- `--read-only` root filesystem with `tmpfs` for `/tmp` and `/var/tmp`
- `--init` (reaps zombies)

## Trusted CAs

Trusted CA certificates are stored in the database and written to a bundle at
startup. The bundle is shared with MCP containers through the
`mcp-gateway-ca` named volume (mounted at `/etc/mcp-gateway`). HTTP MCP
connections use the bundle when verifying TLS. Gateway-side OIDC calls (discovery,
token, userinfo and JWKS) use the same bundle.

Configure with `ca_bundle_volume` (containerized) or
`ca_bundle_path` (bare metal).

## Docker API seam

MCP containers are launched through the Docker-compatible CLI, which talks to
the Docker Engine API at `DOCKER_HOST`. In the shipped stack that is
`tcp://socket-proxy:2375`: a socket proxy on a dedicated internal network,
reachable only by the app. The runtime code (`mcps/runtime/docker.py`) has no
proxy-specific logic -- the alias and port are the whole interface, so the
proxy can be replaced without touching the gateway. The contract, the exact
API operations used, and the validation steps for a replacement are in
[Docker API proxy](../operations/docker-api-proxy.md).

## See also

- [Architecture overview](index.md)
- [Tool exposure](tool-exposure.md)
- [MCP catalog → Transports](../mcp-catalog/transports.md)
- [Docker API proxy](../operations/docker-api-proxy.md)