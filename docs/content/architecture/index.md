---
title: "Architecture"
section: "Architecture"
order: 4
---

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

The MCP transport is mounted **before every application route** (only
FastAPI's own docs routes precede it) and the frontend catch-all is registered
**last**. Only `/mcp/{agent_guid}` is an endpoint: bare `/mcp`
has no handler and falls through to the SPA. `/docs` is also a frontend route,
with Markdown pages bundled into the web app and rendered in the admin or
public shell.
Router inclusion comes from `composition.py`; `MCP_FIRST` and `FRONTEND_LAST`
are explicit sentinels, the lifespan asserts the MCP mount precedes every
application route at startup, and `scripts/check_architecture.py --composition` fails on an orphan
router or a missing sentinel. `main.py` only orchestrates construction:
`http_routes.py` registers `/metrics` and the OAuth route family,
`app_factory.py` builds the MCP sub-app and the lifespan, and the middleware
registry declares each spec's target app (`app` vs the MCP sub-app).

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
  `readOnlyHint`.
- **Manager** — owns desired state per MCP: image, env, mounts, network, and
  transport. It reconciles on config/catalog changes, reconnects with backoff,
  and a heartbeat watchdog detects crashed servers. In a multi-replica
  deployment it only mutates MCPs whose Postgres runtime lease it holds; a
  remote catalog notification also triggers an immediate reconcile.
- **Container runtime** — talks to Docker (through the socket proxy in
  compose) or Podman, launches one container per MCP, and enforces resource
  limits. Adapters are registered in `mcps/runtime/registry.py`; an unknown mode
  fails fast instead of falling back.

### Multi-replica ownership

Container and volume names are global, and MCP client sessions are process-local,
so two gateways must never manage the same MCP. A row in `mcp_runtime_leases`
(with a 30-second TTL, renewed on every manager tick) elects exactly one owner.
The owning replica starts/stops the container and holds the MCP session; other
replicas leave it untouched. `/mcp/{agent_guid}` returns a retryable `503` when
the routing layer sends an agent request to a non-owner. Sticky routing is
therefore required for HA; the retryable response is a safety net, not request
forwarding. Configuration, catalog, and approvals converge through Postgres
`NOTIFY` plus revision polling. The three revisioned snapshots (config, MCP
catalog, skill catalog) are declared once in `db/revisioned.py`; their NOTIFY
channels, poller SQL, and lifecycle wiring are derived from that registry, and
`scripts/check_architecture.py --resources` blocks drift. The two catalog
domains are named in `catalog_registry.py`; `--catalogs` checks that each store,
revision, and router stays wired.

## Frontend registries

The SPA keeps one primary declaration per cross-cutting fact; generated or
derived consumers cannot drift silently:

| Registry | Owner | Gate |
| --- | --- | --- |
| Routes, sidebar, workspace scope | `web/src/lib/routes.json` | `pnpm check:routes` |
| API operations | `scripts/export_openapi.py` → `web/src/api/openapi.json` and `generated/operations.json` | `scripts/check_architecture.py --api`, `pnpm check:api` |
| Query cache keys | `web/src/api/query-keys.ts` | `pnpm check:api` (shared ui-components guard) |
| Module layering, page isolation, runtime cycles | `web/src/architecture.test.ts` | `pnpm test` |
| Docs nav and search | frontmatter in `docs/content/**/*.md` | `pnpm check:docs` |
| Icons and catalog aliases | `web/src/lib/icons.ts`, `web/src/lib/mcp-icons.json` | `pnpm check:icons`, `pnpm check:icons:canonical`, `pnpm check:icons:coverage` |
| CRUD page opt-outs | `web/src/resources.json` | `pnpm check:resources` |

`router.tsx` still declares literal typed paths so TanStack link inference stays
strong; the checker proves it matches the manifest. Endpoint wrappers in
`web/src/api/endpoints.ts` and `skills.ts` resolve to real generated operations,
and operations intentionally outside the SPA are named in
`web/src/api/api-surface.json` with a reason. Simple CRUD pages are descriptors
consumed by `components/ui/resource-manager.tsx`; Trusted CAs is the reference.

## Data stores

- **Postgres** — workspaces, MCPs, agents, roles, policies, sessions, settings.
- **ClickHouse** — audit log only. There is no Postgres audit table and no
  dual-write; the audit viewer returns `503` when ClickHouse is unavailable.

## Package layout

```
app/
  api/          admin HTTP routers
  audit/        ClickHouse writer, spool, relay
  auth/         sessions, OIDC, JWT, protected-resource metadata
  db/           ORM models, session, migrations, group membership sync
  mcps/         catalog, runtime/ (Docker/Podman), manager, connections
  proxy/        MCP gateway server, gatekeeper, RBAC, cache, audit service
  security/     request-size, rate-limit, transport-security middleware
  request_providers.py  neutral request-scoped config/auth dependency providers
  grants.py     neutral grant resolution, cache and cross-replica invalidation
  approval_notifier.py  neutral cross-replica HITL approval wakeups
  frontend.py   SPA / Vite serving
  main.py       application factory and router wiring
```

## See also

- [Connections](connections.md) — stdio/http template, addressing, env delivery
- [Tool exposure](tool-exposure.md) — namespacing, full/search modes, cache