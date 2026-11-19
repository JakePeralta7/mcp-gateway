# Connections

How the gateway connects to MCP servers inside containers.

## Connection template

`mcps/connection.py` implements a Template Method for connections:

```
preflight → ensure image → open transport → initialize session → list tools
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

## stdio transport (default)

The gateway runs the container as a child process (`docker run -i --rm ...`)
and speaks MCP over stdin/stdout. This is the default and works for most
servers.

- Container lifecycle: the gateway starts/stops the process with the connection
- No published ports needed
- Simpler networking (no Docker network required for the MCP container)

## http transport

The container runs its own HTTP MCP server, and the gateway dials it as a
client. Declared in the catalog with `transport: http` and `container_port`.

### Address modes (`GATEWAY_MCP_HTTP_ADDRESS_MODE`)

| Mode | Behavior | Use when |
|------|----------|----------|
| `auto` (default) | `network` if gateway is containerized, else `published` | Most deployments |
| `network` | Address as `http://<container-name>:<port>` | Gateway in Docker, MCPs on same network |
| `published` | Address as `http://127.0.0.1:<published-port>` | Gateway on host, MCPs in Docker |

### Network

HTTP entries join `GATEWAY_MCP_GATEWAY_NETWORK` (default `mcp-gateway-net`).
The gateway and HTTP MCPs share this network so they can resolve each other
by container name.

### Environment delivery (`GATEWAY_MCP_ENV_DELIVERY`)

| Mode | Behavior |
|------|----------|
| `env_file` (default) | Write a private `0600` temp file and pass `--env-file`; secrets never appear in `docker run` argv |
| `argv` | Pass `--env KEY=VALUE` (readable from process list) |
| `auto` | `env_file` when daemon shares filesystem, `argv` for Docker-outside-of-Docker |

## Resource limits (enabled by default)

| Setting | Default | Purpose |
|---------|---------|---------|
| `GATEWAY_MCP_MEMORY_LIMIT_MB` | 512 | Per-MCP memory limit |
| `GATEWAY_MCP_CPUS_LIMIT` | 1.0 | Per-MCP CPU limit |
| `GATEWAY_MCP_PIDS_LIMIT` | 256 | Per-MCP PID limit (prevents fork bombs) |

Containers are also hardened:
- `--cap-drop=ALL`
- `--security-opt no-new-privileges`
- `--read-only` root filesystem with `tmpfs` for `/tmp` and `/var/tmp`
- `--init` (reaps zombies)

## Trusted CAs

Trusted CA certificates are stored in the database and written to a bundle at
startup. The bundle is shared with MCP containers through the
`mcp-gateway-ca` named volume (mounted at `/etc/mcp-gateway`). HTTP MCP
connections use the bundle when verifying TLS.

Configure with `GATEWAY_CA_BUNDLE_VOLUME` (containerized) or
`GATEWAY_CA_BUNDLE_PATH` (bare metal).

## See also

- [Architecture overview](index.md)
- [Tool exposure](tool-exposure.md)
- [MCP catalog → Transports](../mcp-catalog/transports.md)