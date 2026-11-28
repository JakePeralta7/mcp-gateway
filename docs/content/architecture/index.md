# Architecture

## Request paths

| Path | Handler | Auth |
| --- | --- | --- |
| `/mcp/{agent_guid}` | Streamable HTTP transport → gatekeeper | Agent API key or OIDC |
| `/api/admin/*`, `/api/auth/*`, `/api/me` | Admin API routers | Session cookie |
| `/api/health`, `/healthz` | Health | Admin / public |
| `/.well-known/*`, `/oauth/*` | OAuth discovery + AS facade | Public |
| `/docs`, `/docs/*` | In-app documentation (SPA route) | Public |
| everything else | Frontend (SPA or Vite proxy) | Public shell |

The frontend catch-all is registered **last**, and the MCP route is inserted
before it. Only `/mcp/{agent_guid}` is an endpoint: bare `/mcp` has no handler
and falls through to the SPA. `/docs` is also a frontend route, with Markdown
pages bundled into the web app and rendered in the admin or public shell.

## Agent request flow

```
/mcp/{guid}
  → transport + session (one per agent connection)
    → gatekeeper  (RBAC check, tool cache)
      → manager   (container lifecycle, watchdog)
        → container runtime (docker CLI)
          → MCP server container
```

- **Gatekeeper** — resolves the agent and its grants, filters `tools/list`,
  enforces `tools/call`, and serves cached results for tools annotated
  read-only/idempotent.
- **Manager** — owns desired state per MCP: image, env, mounts, network, and
  transport. It reconciles on config/catalog changes, reconnects with backoff,
  and a heartbeat watchdog detects crashed servers. In a multi-replica
  deployment it only mutates MCPs whose Postgres runtime lease it holds; a
  remote catalog notification also triggers an immediate reconcile.
- **Container runtime** — talks to Docker (through the socket proxy in
  compose), launches one container per MCP, and enforces resource limits.

### Multi-replica ownership

Container and volume names are global, and MCP client sessions are process-local,
so two gateways must never manage the same MCP. A row in `mcp_runtime_leases`
(with a 30-second TTL, renewed on every manager tick) elects exactly one owner.
The owning replica starts/stops the container and holds the MCP session; other
replicas leave it untouched. `/mcp/{agent_guid}` returns a retryable `503` when
the routing layer sends an agent request to a non-owner. Sticky routing is
therefore required for HA; the retryable response is a safety net, not request
forwarding. Configuration, catalog, and approvals converge through Postgres
`NOTIFY` plus revision polling.

## Data stores

- **Postgres** — workspaces, MCPs, agents, roles, policies, sessions, settings.
- **ClickHouse** — audit log only. There is no Postgres audit table and no
  dual-write; the audit viewer returns `503` when ClickHouse is unavailable.

## Package layout

```
src/mcp_gateway/
  api/          admin HTTP routers
  audit/        ClickHouse writer, spool, relay
  auth/         sessions, OIDC, JWT, protected-resource metadata
  db/           ORM models, session, migrations, group membership sync
  mcps/         catalog, runtime/ (Docker/Podman), manager, connections
  proxy/        MCP gateway server, gatekeeper, RBAC, cache, audit service
  security/     request-size, rate-limit, transport-security middleware
  frontend.py   SPA / Vite serving
  main.py       application factory and router wiring
```

## See also

- [Connections](connections.md) — stdio/http template, addressing, env delivery
- [Tool exposure](tool-exposure.md) — namespacing, full/search modes, cache