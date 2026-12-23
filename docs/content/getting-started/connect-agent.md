---
title: "Connect an agent"
section: "Getting started"
order: 3
---

# Connect an agent

Agents call the gateway at `/mcp/{agent_guid}` over Streamable HTTP with a
Bearer token. Two authentication modes are supported.

## API key mode (default)

```bash
# 1. Create an agent in the UI (Auth type = api_key)
# 2. Copy the key shown once: mcpk_abc123...

# 3. Initialize (capture the Mcp-Session-Id returned in the response headers)
curl -sS -D headers.txt -X POST http://localhost:8001/mcp/<agent_guid> \
  -H "Authorization: Bearer mcpk_abc123..." \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"my-client","version":"1.0"}}}'
SESSION_ID=$(grep -i '^Mcp-Session-Id:' headers.txt | cut -d' ' -f2 | tr -d '\r')

# 4. List tools in the same session (replay the session id)
curl -X POST http://localhost:8001/mcp/<agent_guid> \
  -H "Authorization: Bearer mcpk_abc123..." \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -H "Mcp-Session-Id: $SESSION_ID" \
  -d '{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}'
```

`tools/list` returns at most 100 tools per page (sorted by namespaced
name). If the response carries a `nextCursor`, repeat the request with
`"params": {"cursor": "<nextCursor>"}` until it is absent; treat
cursors as opaque and discard prior pages if you ever receive a
`-32602` invalid-cursor error. See
[Tool exposure](../architecture/tool-exposure.md#toolslist-ordering-pagination-and-cache-hints)
for the full contract. The SDK client does not walk pages for you:
`session.list_tools()` returns one page, so pass
`params=types.PaginatedRequestParams(cursor=result.next_cursor)` to
continue a walk.

**Environment** (for your agent process):
```env
MCP_GATEWAY_URL=http://localhost:8001/mcp/<agent_guid>
MCP_API_KEY=mcpk_abc123...
```

### Python example (using `mcp` client)

```python
import asyncio
import os
from mcp import ClientSession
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


asyncio.run(main())
```

## OIDC mode

API keys are the shipped compose default. To use OIDC:

1. Set `agent_auth_mode=oauth2` in **Settings → Authentication**.
2. In **Settings → SSO / OIDC**, set `oidc_client_id` and **both** redirect
   URIs — `oidc_redirect_uri` (admin UI callback) and
   `oidc_agent_redirect_uri` (MCP client loopback callback). All three are
   **required** in `oauth2` mode; the gateway rejects the configuration
   without them.
3. Restart the gateway.

Agents have `auth_type=oidc` and bind to the owner's immutable provider `sub`
claim. The gateway accepts the token's `aud` when it contains either
`oidc_audience` or (with the facade enabled) `oidc_client_id`, so leave
`oidc_audience` at the value your IdP actually issues. A startup self-check
logs warnings for a suspicious issuer/audience/scope configuration.

The gateway publishes [RFC 9728 Protected Resource Metadata](https://www.rfc-editor.org/rfc/rfc9728.html)
at `/.well-known/oauth-protected-resource`, so compliant MCP clients can
discover the authorization server automatically. JWKS, authorization and token
URLs are read from the issuer's `/.well-known/openid-configuration` document.

### AS facade (avoids per-connection provider clients)

When `oidc_client_id` is set, the gateway acts as an **Authorization
Server facade**:
- Dynamic Client Registration (DCR) is intercepted at `/oauth/register`
- `/oauth/authorize` and `/oauth/token` are proxied to the issuer using its
  discovered endpoints
- All MCP clients use the same pre-registered `client_id`
- Redirect URIs must exactly match `oidc_agent_redirect_uri` (HTTPS, or RFC 8252
  loopback HTTP); DCR never reflects client-supplied URIs. Admin UI login keeps
  its own `oidc_redirect_uri`.
- Authorization requests require `response_type=code`, `state` and PKCE `S256`;
  the token exchange requires a matching `code_verifier` and redirect URI
- `/oauth/register` and `/oauth/token` are rate-limited (5 requests / 60s)
- `resource` values (RFC 8707) must name `<public_base_url>/mcp` or
  `<public_base_url>/mcp/{agent_guid}`; anything else is `invalid_target`
- When a token request carries a valid per-agent `resource`, the facade
  returns a short-lived gateway token bound to that agent, so a token for one
  agent is rejected on another agent of the same owner. Clients that never
  send `resource` keep the legacy owner-level binding.

Register both user-facing callbacks plus `<public_base_url>/oauth/callback`
(the facade's upstream callback) with the provider client. The facade rewrites
the provider's RFC 9207 `iss` to the gateway issuer before forwarding the code
to the client's loopback callback.

For OpenCode, use a fixed loopback port that matches `oidc_agent_redirect_uri`:

```jsonc
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "servers": {
      "mcp-gateway": {
        "type": "remote",
        "url": "http://localhost:8001/mcp/<agent_guid>",
        "oauth": {
          "client_id": "mcp-gateway",
          "redirect_uri": "http://127.0.0.1:19876/callback",
          "callback_port": 19876,
          "scope": "openid profile email"
        }
      }
    }
  }
}
```

Run `opencode mcp auth mcp-gateway` (or `/mcps`) to sign in.

This avoids creating a new provider client for every agent connection and
prevents the facade from becoming an open redirect or confused deputy.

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
| `401 Invalid credentials` (OIDC) | JWT `sub` does not match the agent/owner subject | Check `oidc_subject` on the agent and owner; re-login if needed |
| `401 Invalid credentials (audience_mismatch)` | Token `aud` is neither `oidc_audience` nor `oidc_client_id` | Set `oidc_audience` to the value the IdP issues (often `oidc_client_id`); check the startup self-check warnings |
| `401 Invalid credentials (resource_mismatch)` | Gateway token was minted for a different agent or resource | Use the token issued for this agent's `/mcp/{agent_guid}` URL |
| `400 invalid_target` | `resource` is not this gateway's PRM root or an agent URL | Send `<public_base_url>/mcp` or `<public_base_url>/mcp/{agent_guid}` |
| OAuth setup fails with an HTML parse error | PRM/metadata route missing — `oauth2` mode not enabled | Set `agent_auth_mode=oauth2` and restart |
| `redirect_uri is not allowed` | MCP client callback differs from `oidc_agent_redirect_uri` | Match the URI and port in both the gateway and MCP client |

## See also

- [Agent authentication](../agent-auth.md) — full auth mode reference
- [Architecture → Tool exposure](../architecture/tool-exposure.md) — namespacing and search mode