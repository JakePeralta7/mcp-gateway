---
title: "Quick start"
section: "Getting started"
order: 1
---

# Quick start

## Prerequisites

- Docker and Docker Compose
- Bootstrap environment variables. For Compose, copy `.env.example` to `.env`
  and set `MCP_GATEWAY_MASTER_KEY` **before** the first `docker compose`
  command below — Compose fails fast if it is unset:

```bash
cp .env.example .env
uv run python -m mcp_gateway.bootstrap --generate
# paste the generated key into MCP_GATEWAY_MASTER_KEY in .env
```

`compose.yaml` assembles the app's `MCP_GATEWAY_DATABASE_URL` from the
Postgres service variables (`POSTGRES_USER`/`POSTGRES_PASSWORD`/`POSTGRES_DB`,
generic local-dev defaults). Bare-metal runs set both
`MCP_GATEWAY_DATABASE_URL` (Postgres DSN including the DB password) and
`MCP_GATEWAY_MASTER_KEY` directly; there is no `bootstrap.toml` file. The
master key encrypts secrets stored in Postgres; everything else — including
ClickHouse, OIDC, auth mode and secrets — is configured in the admin UI: the
first-run wizard creates the admin account (signing you in) and then walks
through the core settings. Creating that first admin requires the
single-use setup token printed in the server logs at startup (see step 2
below).

For local development you can choose `api_key` mode in
**Settings → Authentication** instead of configuring OIDC.

## Start the stack

```bash
docker compose up -d --build        # gateway + Postgres + ClickHouse (+ socket-proxy)
docker compose logs -f app
```

The admin UI is at <http://localhost:8001>, and these docs are at
<http://localhost:8001/docs> (public, no login required). On your first visit
the UI redirects you to the first-run wizard to create the admin user
(bootstrap); there is no login before that step.

Running bare metal (uvicorn) the UI is on `http://127.0.0.1:8000` instead.

## First run walkthrough

### 1. Start the stack

```bash
docker compose up -d --build
```

Wait for the app itself to answer: `curl http://localhost:8001/healthz`.
(`db`, `clickhouse`, and the app define healthchecks in `compose.yaml`; the
app's probes liveness (`/healthz`) only and boots fail-open while
ClickHouse is still starting, so do not wait for every service — or for
`/readyz` — to report ready during boot.)

### 2. Bootstrap the admin user

Open <http://localhost:8001>. You'll be redirected to the bootstrap page.
First retrieve the single-use setup token from the server logs:

```bash
docker compose logs app | grep setup_token=
```

Paste that `setup_token=` value into the wizard's **Setup token** field,
then enter a username and a password of at least 15 characters (common or
blocklisted passwords are rejected). This creates the first admin user and
signs you in. The token rotates on every startup while no admin exists —
each restart mints a fresh one (resetting the attempt budget) and kills
tokens from previous boots, so always use the `setup_token=` line from the
**latest** boot. Wrong tokens count against a budget of 10 attempts; if the
budget is exhausted, restart the gateway (`docker compose restart app`) to
mint a new token and read the new log line. As a host-level recovery,
`python -m mcp_gateway.cli create-admin` creates the first admin without
the token — see [Bootstrap & first-run setup](bootstrap.md).

### 3. Configure the deployment in the UI

Open **Settings** and review the sections. At minimum set:

- **Auth**: `agent_auth_mode` (`api_key` for local testing)
- **OIDC**: `oidc_client_secret` (write-only) when using OIDC
- **Audit**: `clickhouse_url`, `clickhouse_database`, and
  `clickhouse_user`/`clickhouse_password` if they differ from the Compose
  defaults

Changes are stored in Postgres and audited. Keys marked *restart required* are
applied on the next app start.

### 4. Add an MCP from the catalog

Navigate to **MCPs → Catalog**. Pick a server (e.g., **Fetch**) and click
**Add MCP**. Fill in any required environment variables (for Fetch,
none are required). Catalog entries are managed through
`/api/admin/mcp-catalog`; changes are stored in Postgres and apply without a
restart.

### 5. Create a workspace and agent

Go to **Access → Workspaces** and click **Create workspace**. Create a
workspace (e.g., "Production").

Then open **Agents** and click **Add agent**:
- Name: `my-agent`
- Workspace: the one you just created
- Auth type: `api_key` (simpler for testing)

The API key (`mcpk_...`) is shown **once** — copy it.

### 6. Grant tool access

In **Access → Policies**, click **Create policy**:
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