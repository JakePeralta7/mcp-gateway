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
- A `.env` file with OIDC settings (for the default `oauth2` auth mode):

```env
GATEWAY_OIDC_ISSUER_URL=https://keycloak.example.com/realms/mcp-gateway
GATEWAY_OIDC_CLIENT_SECRET=<from keycloak>
GATEWAY_PUBLIC_BASE_URL=http://localhost:8001
```

See `.env.example` for all options. For local development with `api_key` mode,
you can skip the OIDC variables and set `GATEWAY_AGENT_AUTH_MODE=api_key`.

## First run walkthrough

### 1. Start the stack

```bash
docker compose up -d --build
```

Wait for all services to report healthy (`docker compose ps`).

### 2. Bootstrap the admin user

Open <http://localhost:8001>. You'll be redirected to the bootstrap page.
Enter a username and password. This creates the first admin user.

### 3. Add an MCP from the catalog

Navigate to **MCPs → Catalog**. Pick a server (e.g., **Fetch**) and click
**Add to workspace**. Fill in any required environment variables (for Fetch,
none are required).

### 4. Create a workspace and agent

Go to **Workspaces → New**. Create a workspace (e.g., "Production").

Then **Agents → New**:
- Name: `my-agent`
- Workspace: the one you just created
- Auth type: `api_key` (simpler for testing)

The API key (`mcpk_...`) is shown **once** — copy it.

### 5. Grant tool access

In **Policies → New**, create a policy:
- Name: `fetch-policy`
- Add permission: MCP = Fetch, Tool = `fetch` (or `*` for all)
- Assign the policy to your agent.

### 6. Test the agent endpoint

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