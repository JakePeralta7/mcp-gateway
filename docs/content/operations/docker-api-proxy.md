---
title: "Docker API proxy"
section: "Operations"
order: 30
---

# Docker API proxy (replaceable seam)

The gateway never holds the raw Docker daemon socket. In the shipped Compose
stack the `socket-proxy` service (today
`tecnativa/docker-socket-proxy`) is the only holder of
`/var/run/docker.sock`, and the app talks to the Docker Engine API through it
at `DOCKER_HOST=tcp://socket-proxy:2375`.

This page is the contract a replacement must satisfy. The proxy is a
deliberately swappable component: the gateway has no proxy-specific code, so
replacing it must not require an application change.

## The contract

- **Alias and port**: service name and network alias `socket-proxy`, port
  `2375`. Any replacement must answer at that alias and port.
- **Protocol**: Docker Engine API over plain HTTP (the network is internal
  and only the app is attached; TLS is not part of the seam today).
- **Sole socket holder**: the replacement is the only service with
  `/var/run/docker.sock` mounted. The socket is never mounted into the app or
  any MCP container.
- **App-side stability**: `DOCKER_HOST=tcp://socket-proxy:2375` stays
  byte-identical; `docker_socket` in Settings accepts the same
  `tcp://`/`http://`/`https://` endpoint forms.
- **Network isolation**: the proxy lives only on the internal `docker-api`
  Compose network, together with the app. Nothing else (`db`,
  `clickhouse`, `egress-proxy`, `jaeger`, or any spawned MCP container) may
  join it or reach the proxy by any other path.

## API surface the gateway actually uses

Derived from `src/mcp_gateway/mcps/runtime/docker.py` (CLI calls) and the
stdio launch path in `src/mcp_gateway/mcps/connection.py`. The gateway drives
the Docker CLI, so the table lists the CLI operation and the Engine API
requests it produces.

| Gateway operation | Engine API |
| --- | --- |
| every CLI invocation (version negotiation) | `GET /_ping`, `GET /version` (`GET /info` is currently allowed too) |
| `docker run --rm -i ...` (stdio MCP) | `POST /containers/create`, `POST /containers/{id}/attach` (hijack), `POST /containers/{id}/start`, `POST /containers/{id}/wait`, `DELETE /containers/{id}` |
| `docker run --rm -d ...` (http MCP) | `POST /containers/create`, `POST /containers/{id}/start` |
| `docker rm -f` | `POST /containers/{id}/stop` or `/kill`, then `DELETE /containers/{id}` |
| `docker inspect` | `GET /containers/{id}/json` |
| `docker ps -a --filter name=^...` | `GET /containers/json` |
| `docker logs --tail N` | `GET /containers/{id}/logs` |
| `docker port` | `GET /containers/{id}/json` (port map is read from the inspect body) |
| `docker image inspect` | `GET /images/{name}/json` |
| `docker pull` | `POST /images/create` (progress stream) |
| `docker network inspect` | `GET /networks/{name}` |
| `docker network create [--internal]` | `POST /networks/create` |
| `docker volume rm -f` | `DELETE /volumes/{name}` |

Notes for implementers:

- **Attach is the hard part.** `docker run -i` uses
  `POST /containers/{id}/attach?stream=1&stdin=1&stdout=1` with an HTTP
  upgrade: the response is `101 UPGRADED` and the connection becomes a raw,
  bidirectional byte stream carrying the MCP JSON-RPC session. It is not a
  normal request/response endpoint.
- **Create carries the launch policy.** Everything the runtime enforces is
  folded into the `POST /containers/create` body: `--network`, named volumes
  and bind mounts, `--tmpfs`, `--cap-drop=ALL`, `--security-opt
  no-new-privileges`, `--read-only`, `--init`, memory/CPU/PID limits,
  `--stop-timeout`, env, labels, and loopback port bindings.
- **Named volumes** referenced by `--mount` may be auto-created by the daemon
  during create; the gateway itself only calls `volume rm` directly. No
  shipped catalog entry declares mounts or volumes, but the gateway always
  injects the shared CA bundle (a named volume when containerized, a host
  path only in bare-metal mode) and a persistent data volume.
- **Not used today**: image list, network connect/disconnect/remove, volume
  create/inspect, `exec`, `build`, `commit`, `cp`/archive, `events`,
  `stats`, `update`, `rename`, `pause`, swarm and plugin APIs. A replacement
  can deny all of them.

## Security requirements for a replacement

The current proxy is section-toggle based; a replacement must be stricter.

1. **Exact request allowlist**, by method and path (the table above), with
   everything else denied by default -- not `CONTAINERS=1`-style section
   switches. In particular deny `/exec`, `/build`, `/commit`, `/archive`,
   `/update`, `/system/*` beyond ping/version/info, `/auth`, `/secrets`,
   `/configs`, swarm endpoints, and network connect/disconnect/remove.
2. **Validate the create body.** Reject `Privileged: true`; host PID, IPC,
   UTS or user namespaces; `Devices`; added capabilities; unexpected
   `SecurityOpt`; and host bind mounts except an explicit allowlist (the only
   host bind mount the gateway can produce is the trusted CA bundle path in
   bare-metal mode -- in Compose it is a named volume). Also reject any
   requested network that is not one of the known MCP tier networks or
   `none`: an MCP container must never join `docker-api` or `default`.
3. **No reachability beyond the app.** Only the internal `docker-api`
   network, no published ports, and no attachment for other services or MCP
   containers.
4. **Audit every API call**: method, path, container name/id, and response
   status, with credentials and env values redacted. Log denials too.
5. **Run unprivileged**: non-root user, read-only root filesystem,
   `cap_drop: [ALL]`, `no-new-privileges`, and the socket mounted
   read-only -- the same posture the app service uses.

## Validating a replacement

1. **Static checks** (the seam topology and env are pinned by
   `tests/static/test_docker_api_seam.py`):

   ```bash
   MCP_GATEWAY_MASTER_KEY=... docker compose config -q
   uv run pytest tests/static -q
   ```

2. **Real lifecycle smoke** against the candidate with the same
   `DOCKER_HOST=tcp://socket-proxy:2375` (run from a container attached to
   `docker-api`; do not disturb the live stack):

   ```bash
   # stdio path: create + attach (hijack) + wait + remove
   docker run --rm -i --name mcp-gw-smoke --network none \
     alpine:3.20 sh -c 'cat >/dev/null; echo attached'
   # detached path: create/start, inspect, logs, port, forced remove
   docker run --rm -d --name mcp-gw-smoke-http --network none \
     alpine:3.20 sleep 30
   docker inspect mcp-gw-smoke-http
   docker logs --tail 5 mcp-gw-smoke-http
   docker rm -f mcp-gw-smoke-http
   # network/volume operations the runtime performs
   docker network create --internal mcp-gw-smoke-net
   docker network inspect mcp-gw-smoke-net
   docker network rm mcp-gw-smoke-net
   docker volume create mcp-gw-smoke-vol
   docker volume rm -f mcp-gw-smoke-vol
   ```

   Then connect one real MCP through the gateway (stdio and http) and confirm
   a tool call succeeds end to end.
3. **Negative checks** (expected to be denied):

   ```bash
   curl -s http://socket-proxy:2375/version                      # allowed
   curl -s -X POST http://socket-proxy:2375/containers/<id>/exec  # denied
   curl -s -X POST http://socket-proxy:2375/build                 # denied
   curl -s -X POST http://socket-proxy:2375/networks/create \
     -d '{"Name":"x"}'                                           # denied or validated
   ```

## Current state

`tecnativa/docker-socket-proxy` is a compatibility layer, not the final
security boundary: it exposes whole API sections (`CONTAINERS`, `IMAGES`,
`NETWORKS`, `VOLUMES`), method switches (`POST`, `DELETE`), and an `ATTACH`
switch for the hijacked stdio stream, with `EXEC` disabled. Section toggles
cannot express the method+path allowlist or the create-body validation above
and the proxy does not know which container spec is legitimate.

The end state is one of:

- a narrow custom proxy (method+path allowlist, create-body validation,
  structured audit log), or
- a rootless runtime (e.g. rootless Docker or Podman) so the daemon itself
  runs unprivileged and the proxy seam becomes unnecessary.

Until then, keep the proxy isolated on `docker-api` and treat its allowlist
as the outer layer of defense in depth.
