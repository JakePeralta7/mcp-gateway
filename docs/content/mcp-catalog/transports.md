# Transports

How the gateway connects to MCP servers.

## stdio (default)

The gateway runs the container as a child process (`docker run -i --rm ...`)
and speaks MCP over stdin/stdout.

- **Lifecycle**: Gateway starts/stops the process with the connection
- **Networking**: No published ports needed; simpler (no Docker network required)
- **Use when**: Server speaks MCP over stdio (most reference servers)

Catalog config:
```yaml
transport: stdio
# command: []  # optional override of image entrypoint
```

## http

The container runs its own HTTP MCP server, and the gateway dials it as a
client. Declared with `transport: http` and `container_port`.

```yaml
transport: http
container_port: 8045
path: /mcp
publish: false
network: mcp-gateway-net
headers:
  Authorization: "Bearer ${POZNOTE_MCP_AUTH_TOKEN}"
```

### Address modes (`GATEWAY_MCP_HTTP_ADDRESS_MODE`)

| Mode | Behavior | Use when |
|------|----------|----------|
| `auto` (default) | `network` if gateway containerized, else `published` | Most deployments |
| `network` | `http://<container-name>:<port>` | Gateway in Docker, MCPs on shared network |
| `published` | `http://127.0.0.1:<published-port>` | Gateway on host, MCPs in Docker |

### Network

HTTP entries join `GATEWAY_MCP_GATEWAY_NETWORK` (default `mcp-gateway-net`).
The gateway and HTTP MCPs share this network so they can resolve each other
by container name.

### Environment delivery (`GATEWAY_MCP_ENV_DELIVERY`)

| Mode | Behavior |
|------|----------|
| `env_file` (default) | Write private `0600` temp file, pass `--env-file`; secrets never in `docker run` argv |
| `argv` | Pass `--env KEY=VALUE` (readable from process list) |
| `auto` | `env_file` when daemon shares filesystem, `argv` for Docker-outside-of-Docker |

### HTTP headers

Headers support `${ENV_VAR}` interpolation. The variable is resolved from the
container's environment at request time.

```yaml
headers:
  Authorization: "Bearer ${API_TOKEN}"
  X-Custom: "static-value"
```

## Resource limits (both transports)

| Setting | Default |
|---------|---------|
| `GATEWAY_MCP_MEMORY_LIMIT_MB` | 512 |
| `GATEWAY_MCP_CPUS_LIMIT` | 1.0 |
| `GATEWAY_MCP_PIDS_LIMIT` | 256 |

Containers also get:
- `--cap-drop=ALL`
- `--security-opt no-new-privileges`
- `--read-only` root fs with `tmpfs` for `/tmp`, `/var/tmp`
- `--init`

## Trusted CAs (http only)

CA bundle shared via `mcp-gateway-ca` volume (`/etc/mcp-gateway`). Configure
with `GATEWAY_CA_BUNDLE_VOLUME` (containerized) or `GATEWAY_CA_BUNDLE_PATH`
(bare metal).

## See also

- [MCP catalog](index.md) — full field reference
- [Lifecycle](lifecycle.md) — operations on running MCPs
- [Architecture → Connections](../architecture/connections.md)