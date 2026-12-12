---
title: "Transports"
section: "MCP catalog"
order: 18
---

# Transports

How the gateway connects to MCP servers.

## stdio (default)

The gateway runs the container as a child process (`docker run -i --rm ...`)
and speaks MCP over stdin/stdout.

- **Lifecycle**: Gateway starts/stops the process with the connection
- **Networking**: No published ports needed. The container launches with
  `--network none` by default and cannot reach the host, other containers,
  or the internet; name the gateway network to opt into outbound egress
- **Use when**: Server speaks MCP over stdio (most reference servers)

Catalog config:
```yaml
transport: stdio
# command: []  # optional override of image entrypoint
# network: mcp-gateway-net  # opt into outbound egress (default: none)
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

### Address modes (`mcp_http_address_mode`)

| Mode | Behavior | Use when |
|------|----------|----------|
| `auto` (default) | `network` if gateway containerized, else `published` | Most deployments |
| `network` | `http://<container-name>:<port>` | Gateway in Docker, MCPs on shared network |
| `published` | `http://127.0.0.1:<published-port>` | Gateway on host, MCPs in Docker |

### Network

HTTP entries join `mcp_gateway_network` (default `mcp-gateway-net`).
The gateway and HTTP MCPs share this network so they can resolve each other
by container name. A catalog `network` may only be unset, `none`, or that
configured gateway network name — `host`, `bridge`, `default`, and arbitrary
network names are rejected at validation (shipped YAML, admin API, and DB
catalog writes alike).

### Environment delivery (`mcp_env_delivery`)

| Mode | Behavior |
|------|----------|
| `env_file` | Write a private `0600` file in `mcp_env_dir`, pass `--env-file`; secrets never in `docker run` argv |
| `argv` | Pass `--env KEY=VALUE` (readable from process list) |
| `auto` (default) | Use `env_file` when `mcp_env_dir` is usable or the daemon shares the process filesystem; otherwise fall back to `argv` |

The shipped Compose stack mounts `/var/lib/mcp-gateway/env` at the same path on
the host and in the app container. Keep `mcp_env_dir` pointed there unless your
daemon can otherwise read the gateway's files.

### Network isolation

Stdio MCPs launch with `--network=none` by default. An entry opts into
outbound egress by setting `network` to the configured gateway network;
`disable_network: true` remains an explicit opt-out for stdio entries.
HTTP MCPs cannot use `disable_network` because they need a network to be
reachable. A Docker-level host allowlist (`allow_hosts`) is **not**
implemented — the daemon has no portable per-container egress ACL — so use a
separate firewall/network policy where that control is required.

### HTTP headers

Headers support `${ENV_VAR}` interpolation. The variable is resolved from the
container's environment at request time. The same own-env-only rule applies
to `${VAR}` references inside env values themselves: they resolve against
the MCP's own env vars (chaining allowed), never against the gateway
process environment.

```yaml
headers:
  Authorization: "Bearer ${API_TOKEN}"
  X-Custom: "static-value"
```

## Resource limits (both transports)

| Setting | Default |
|---------|---------|
| `mcp_memory_limit_mb` | 512 |
| `mcp_cpus_limit` | 1.0 |
| `mcp_pids_limit` | 256 |

Containers also get:
- `--cap-drop=ALL`
- `--security-opt no-new-privileges`
- `--read-only` root fs with `tmpfs` for `/tmp`, `/var/tmp`
- `--init`

## Trusted CAs (http only)

CA bundle shared via `mcp-gateway-ca` volume (`/etc/mcp-gateway`). Configure
with `ca_bundle_volume` (containerized) or `ca_bundle_path`
(bare metal).

## See also

- [MCP catalog](index.md) — full field reference
- [Lifecycle](lifecycle.md) — operations on running MCPs
- [Architecture → Connections](../architecture/connections.md)