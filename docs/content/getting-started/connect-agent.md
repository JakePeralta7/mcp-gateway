# Connect an agent

Agents call the gateway at `/mcp/{agent_guid}` over Streamable HTTP with a
Bearer token. Two authentication modes are supported.

## API key mode (default)

```bash
# 1. Create an agent in the UI (Auth type = api_key)
# 2. Copy the key shown once: mcpk_abc123...

# 3. Initialize
curl -X POST http://localhost:8001/mcp/<agent_guid> \
  -H "Authorization: Bearer mcpk_abc123..." \
  -H "Content-Type: application/json" \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"my-client","version":"1.0"}}}'
```

**Environment** (for your agent process):
```env
MCP_GATEWAY_URL=http://localhost:8001/mcp/<agent_guid>
MCP_API_KEY=mcpk_abc123...
```

### Python example (using `mcp` client)

```python
import os
from mcp import ClientSession, StdioServerParameters
from mcp.client.streamable_http import streamablehttp_client

async def main():
    url = os.environ["MCP_GATEWAY_URL"]
    api_key = os.environ["MCP_API_KEY"]

    async with streamablehttp_client(
        url,
        headers={"Authorization": f"Bearer {api_key}"},
    ) as (read, write, _):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            print(f"Available: {[t.name for t in tools.tools]}")
            # Call a tool: result = await session.call_tool("workspace__mcp__tool", {...})
```

## OIDC mode (shipped compose default)

The shipped compose uses Keycloak. Agents are created with `auth_type=oidc`
and the JWT `preferred_username` must match the agent owner's username.

### Agent configuration

```env
MCP_GATEWAY_URL=http://localhost:8001/mcp/<agent_guid>
OIDC_ISSUER_URL=https://keycloak.example.com/realms/mcp-gateway
OIDC_CLIENT_ID=mcp-gateway
OIDC_CLIENT_SECRET=<from keycloak>
OIDC_SCOPES=openid profile email
```

The gateway publishes [RFC 9728 Protected Resource Metadata](https://www.rfc-editor.org/rfc/rfc9728.html)
at `/.well-known/oauth-protected-resource`, so compliant MCP clients can
discover the authorization server automatically.

### AS facade (avoids per-connection Keycloak clients)

When `GATEWAY_OIDC_CLIENT_ID` is set, the gateway acts as an **Authorization
Server facade**:
- Dynamic Client Registration (DCR) is intercepted at `/oauth/register`
- `/oauth/authorize` and `/oauth/token` are proxied to Keycloak
- All MCP clients use the same pre-registered `client_id`

This avoids creating a new Keycloak client for every agent connection.

## Connection details

| Setting | Value |
|---------|-------|
| Protocol | Streamable HTTP (MCP 2024-11-05) |
| Endpoint | `/mcp/{agent_guid}` |
| Auth | `Authorization: Bearer <token>` |
| Methods | `POST`, `GET` (SSE), `DELETE` |
| Session ID | `Mcp-Session-Id` header (returned on initialize) |

## Troubleshooting

| Symptom | Cause | Fix |
|---------|-------|-----|
| `401 Missing bearer token` | No `Authorization` header | Include the API key or OIDC token |
| `401 Invalid credentials` | Wrong key / expired token | Rotate the API key or re-authenticate |
| `404` | Wrong agent GUID | Check the agent GUID in the UI |
| `403` (OIDC) | `preferred_username` mismatch | Ensure JWT username = agent owner username |

## See also

- [Agent authentication](../agent-auth.md) — full auth mode reference
- [Architecture → Tool exposure](../architecture/tool-exposure.md) — namespacing and search mode