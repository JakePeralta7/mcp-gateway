---
title: "Quick start"
section: "Getting started"
order: 1
---

# Quick start

```bash
docker compose up -d --build        # gateway + Postgres + ClickHouse
docker compose logs -f app
```

The admin UI is at <http://localhost:8001>, and these docs are at
<http://localhost:8001/docs> (public, no login required). On first login the UI
prompts you to create the admin user (bootstrap).

Running bare metal (uvicorn) the UI is on `http://127.0.0.1:8000` instead.

## Prerequisites

- Docker and Docker Compose
- A `bootstrap.toml` file next to `docker-compose.yml`:

```bash
cp bootstrap.toml.example bootstrap.toml
uv run python -m mcp_gateway.bootstrap --generate  # paste into master_key
```

`bootstrap.toml` contains only the Postgres DSN and the master encryption key.
Everything else — including ClickHouse, OIDC, auth mode and secrets — is
configured in the admin UI after the first login.

For local development you can choose `api_key` mode in
**Settings → Authentication** instead of configuring OIDC.

## First run walkthrough

### 1. Start the stack

```bash
docker compose up -d --build
```

Wait for all services to report healthy (`docker compose ps`).

### 2. Bootstrap the admin user

Open <http://localhost:8001>. You'll be redirected to the bootstrap page.
Enter a username and password. This creates the first admin user.

### 3. Configure the deployment in the UI

Open **Settings** and review the sections. At minimum set:

- **Auth**: `agent_auth_mode` (`api_key` for local testing)
- **OIDC**: `oidc_client_secret` (write-only) when using OIDC
- **Audit**: `clickhouse_url` and `clickhouse_database` if they differ from the
  Compose defaults

Changes are stored in Postgres and audited. Keys marked *restart required* are
applied on the next app start.

### 4. Add an MCP from the catalog

Navigate to **MCPs → Catalog**. Pick a server (e.g., **Fetch**) and click
**Add to workspace**. Fill in any required environment variables (for Fetch,
none are required). Catalog entries are managed through
`/api/admin/mcp-catalog`; changes are stored in Postgres and apply without a
restart.

### 5. Create a workspace and agent

Go to **Workspaces → New**. Create a workspace (e.g., "Production").

Then **Agents → New**:
- Name: `my-agent`
- Workspace: the one you just created
- Auth type: `api_key` (simpler for testing)

The API key (`mcpk_...`) is shown **once** — copy it.

### 6. Grant tool access

In **Policies → New**, create a policy:
- Name: `fetch-policy`
- Add permission: MCP = Fetch, Tool = `fetch` (or `*` for all)
- Assign the policy to your agent.

### 7. Test the agent endpoint

```bash
curl -X POST http://localhost:8001/mcp/<agent_guid> \
  -H "Authorization: Bearer mcpk_..." \
  -H "Content-Type: application/json" \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"test","version":"1.0"}}}'
```

You should get an MCP `initialize` response. Call `tools/list` to see the
namespaced tools.

## Next steps

- [Connect an agent](connect-agent.md) — detailed client configuration
- [MCP catalog](../mcp-catalog/index.md) — all available servers and how to add custom ones
- [Architecture](../architecture/index.md) — request flow and component overview