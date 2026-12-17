---
title: "Overview"
section: ""
order: 0
---

# MCP Gateway

A centralized proxy between AI agents and downstream [Model Context Protocol](https://modelcontextprotocol.io)
(MCP) tools. It adds RBAC, audit logging, tool-result caching, and an admin UI
on top of containerized MCP servers.

## What it does

- **One endpoint per agent** — agents connect to `/mcp/{agent_guid}` over
  Streamable HTTP and authenticate with an API key or an OIDC token.
- **Namespaced tools** — every downstream tool is exposed as
  `{workspace}__{mcp}__{tool}` and filtered per agent by RBAC.
- **Supervised containers** — the gateway pulls, starts, monitors, and
  reconnects one container per configured MCP.
- **Audit in ClickHouse** — every admin action and tool call is recorded,
  fail-open if the audit store is unavailable.
- **Admin UI** — manage workspaces, MCPs, agents, policies, and audit from
  the browser.

## At a glance

```
                       ┌─────────────────────────────────────────────┐
  agents (MCP client)  │              mcp-gateway                    │
  ── Bearer key ──────►│  /mcp/{agent_guid}  Streamable HTTP         │
                       │   └─ session/transport layer                │
                       │       └─ gatekeeper (RBAC + tool cache)     │
                       │           └─ manager (lifecycle, watchdog)  │
                       │               └─ container runtime          │
                       │                   └─ MCP servers (docker)   │
                       ├─────────────────────────────────────────────┤
  admins (browser) ───►│  /api/admin/*  session-cookie auth          │
  readers (browser) ──►│  /docs         in-app documentation         │
                       └─────────────────────────────────────────────┘
```

Start with the [Quick start](getting-started/quickstart.md) or
[Connect an agent](getting-started/connect-agent.md).

## Documentation map

| Section | Pages |
|---------|-------|
| Getting started | [Quick start](getting-started/quickstart.md) · [Bootstrap & first-run setup](getting-started/bootstrap.md) · [Connect an agent](getting-started/connect-agent.md) |
| Architecture | [Overview](architecture/index.md) · [Connections](architecture/connections.md) · [Tool exposure](architecture/tool-exposure.md) · [Protocol & supply chain](architecture/protocol-and-supply-chain.md) |
| Operations | [Overview](operations/index.md) · [Configuration](operations/configuration.md) · [Docker API proxy](operations/docker-api-proxy.md) · [Observability](operations/observability.md) · [Alerting and runbooks](operations/alerting.md) · [Database](operations/database.md) · [Troubleshooting](operations/troubleshooting.md) |
| Security | [Overview](security/index.md) · [HITL approvals](security/approvals.md) · [Users, groups & sharing](security/users-groups-sharing.md) · [Agent authentication](agent-auth.md) |
| MCP catalog | [Reference](mcp-catalog/index.md) · [Transports](mcp-catalog/transports.md) · [Lifecycle](mcp-catalog/lifecycle.md) |
| Skills | [Overview](skills/index.md) · [Operations](skills/operations.md) · [HTTP catalogs](skills/http-catalog.md) |
| API reference | [Endpoints](api.md) · [Admin API reference](development/api-reference.md) |
| Development | [Setup](development/index.md) · [Testing](development/testing.md) · [Writing docs](development/writing-docs.md) |