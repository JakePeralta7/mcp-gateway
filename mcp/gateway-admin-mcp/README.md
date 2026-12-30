# mcp-gateway admin MCP (`mcp-gateway-admin-mcp`)

> **High privilege.** This server can administer an mcp-gateway instance: it
> can read workspaces, MCPs, agents, policies, groups, skills and audit data, and
> when writes are enabled it can create, update and delete workspaces, policies
> and memberships. Treat its token like an administrator credential and run it
> only where that is intended.

A standalone **stdio** MCP server for the mcp-gateway admin REST API. It wraps
[`mcp-gateway-client`](../../clients/python) and speaks only the committed
public contract (`/api/v1`, `bearerAuth`). It is not the gateway's agent
endpoint and it does not import the gateway application.

## Names and layout

| Item | Value |
| --- | --- |
| Repository path | `mcp/gateway-admin-mcp` |
| Distribution | `mcp-gateway-admin-mcp` |
| Import package | `gateway_admin_mcp` |
| Console script | `gateway-admin-mcp` |
| Python | `>=3.14` |

The project is an independent uv project (it is not a member of the root
workspace) and depends on `mcp-gateway-client==0.1.0` through a **path source**
to `../../clients/python` until the client is published to PyPI. It imports no
server code from the `app` package.

## Topology and catalog exposure

- This is a **separate external stdio admin MCP**. Admin tools are **never**
  added to the agent data-plane endpoint `/mcp/{agent_guid}`; that endpoint
  keeps its `mcpk_` keys and its own tool surface.
- **No gateway catalog entry is added.** Catalog exposure of an admin MCP would
  let an agent reconfigure the gateway (a control-plane loop). It is a separate,
  explicit, high-privilege operator decision and is not made here. The gateway
  catalog (`mcps/catalog_data/*.yaml`) is unchanged.
- The admin MCP is external-first: an operator runs it next to their agent
  runtime, pointed at the gateway.

## Security model

Defense in depth; the **API server's scope enforcement is the authorization
boundary** (hub ADRs 0022, 0027 and 0042; ecosystem ADRs live only in the
`master` hub).

1. **Allowlist.** Every tool maps to one operation of the public contract.
   `src/gateway_admin_mcp/allowlist.py` is the single table; tests prove it
   covers exactly the public operations minus the documented exclusions and
   that no forbidden family is reachable.
2. **Read-only by default.** `MCP_GATEWAY_READ_ONLY` defaults to `true`; write
   tools are not registered at all. Write tools register only when it is
   explicitly `false` **and** the operator declares a write-scope token with
   `MCP_GATEWAY_TOKEN_WRITE_SCOPE=true`. No public endpoint reports a token's
   scopes, so this gate fails closed.
3. **`ReadOnlyGuard` at two seams.** Registration hides write tools, and a
   client plugin refuses any non-safe HTTP method that still reaches
   `mcp-gateway-client` (for example when a write helper is called directly).
4. **Annotations + confirmation.** Every tool is annotated `READ_ONLY`,
   `WRITE_SAFE` or `WRITE_DESTRUCTIVE`. Destructive tools take
   `confirm: bool = false` and refuse without `confirm=true`.
5. **Coded errors.** RFC 9457 problem fields (`code`, `detail`, `errors`,
   `blockers`, `request_id`) are preserved (redacted) in a stable error-code
   table.
6. **Redaction.** The token is a `SecretStr` and is never logged or rendered;
   messages are scrubbed of configured secrets, `mcpapi_`/`mcpk_` values,
   bearer headers, `key=value` secrets and URL userinfo.
7. **Correlation.** Each tool call gets a correlation id, sent as
   `X-Request-ID` and included in stderr logs.

### Deliberately excluded

Token management, login/logout/OIDC, bootstrap/setup, configuration/settings
and secrets, user administration, approvals, ad-hoc audit SQL, MCP catalog
administration, credential/token minting or rotation, and MCP/agent/group/skill
mutations (the public token contract does not expose them). The gateway-wide
cache flush is also excluded: it is an operational action with cross-tenant
impact, not a resource mutation; cache statistics are exposed read-only.
Health/readiness and gateway configuration reads are not available either:
`/api/health` is admin-only and outside the public contract, and
configuration/settings are a forbidden token family.

## Configuration

Environment only; there is no file, argv or database configuration.

| Variable | Required | Default | Meaning |
| --- | --- | --- | --- |
| `MCP_GATEWAY_URL` | yes | - | Gateway base URL (plain `http` needs `MCP_GATEWAY_ALLOW_INSECURE_HTTP`). |
| `MCP_GATEWAY_API_TOKEN` | yes | - | `mcpapi_` REST token (`SecretStr`; never logged). |
| `MCP_GATEWAY_TIMEOUT` | no | `30` | Read/write timeout in seconds (max 120). |
| `MCP_GATEWAY_READ_ONLY` | no | `true` | `true` registers no write tools. |
| `MCP_GATEWAY_TOKEN_WRITE_SCOPE` | no | `false` | Declares the token has `write` scope; needed with `READ_ONLY=false` for writes. |
| `MCP_GATEWAY_MAX_ROWS` | no | `100` | Hard cap on rows returned by list tools. |
| `MCP_GATEWAY_ALLOW_INSECURE_HTTP` | no | `false` | Allow a plain-http gateway URL. |
| `MCP_GATEWAY_ALLOW_PRIVATE_NETWORK` | no | `false` | Allow a loopback/intranet gateway address. |

## Run

```bash
uv sync --group dev
MCP_GATEWAY_URL=https://mcp-gateway.example.com \
MCP_GATEWAY_API_TOKEN=... \
uv run gateway-admin-mcp
# or: uv run python -m gateway_admin_mcp
```

Logs go to stderr; stdout is MCP stdio only.

### Client configuration (generic stdio)

```json
{
  "mcpServers": {
    "mcp-gateway-admin": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/mcp-gateway/mcp/gateway-admin-mcp", "gateway-admin-mcp"],
      "env": {
        "MCP_GATEWAY_URL": "https://mcp-gateway.example.com",
        "MCP_GATEWAY_API_TOKEN": "mcpapi_...",
        "MCP_GATEWAY_READ_ONLY": "true"
      }
    }
  }
}
```

The token may also be passed through the client's own environment passthrough;
it is never a command-line argument.

## Tools

56 tools wrap 56 of the 57 public operations (the cache flush is excluded).
Reads are always registered; writes only in write mode.

| Tool | Operation | Access |
| --- | --- | --- |
| `gateway_identity` | `getMe` | read |
| `list_workspaces` | `getWorkspaces` | read |
| `get_workspace` | `getWorkspacesByWorkspaceId` | read |
| `list_workspace_agents` | `getWorkspacesByWorkspaceIdAgents` | read |
| `list_workspace_audit` | `getWorkspacesByWorkspaceIdAudit` | read |
| `get_workspace_cache_stats` | `getWorkspacesByWorkspaceIdCacheStats` | read |
| `list_workspace_groups` | `getWorkspacesByWorkspaceIdGroups` | read |
| `list_workspace_invitable_groups` | `getWorkspacesByWorkspaceIdInvitableGroups` | read |
| `list_workspace_invitable_users` | `getWorkspacesByWorkspaceIdInvitableUsers` | read |
| `list_workspace_catalog` | `getWorkspacesByWorkspaceIdMcpCatalog` | read |
| `list_workspace_mcps` | `getWorkspacesByWorkspaceIdMcps` | read |
| `list_workspace_members` | `getWorkspacesByWorkspaceIdMembers` | read |
| `list_workspace_policies` | `getWorkspacesByWorkspaceIdPolicies` | read |
| `admin_list_workspaces` | `getAdminWorkspaces` | read |
| `admin_get_workspace` | `getAdminWorkspacesByWorkspaceId` | read |
| `admin_list_workspace_members` | `getAdminWorkspacesByWorkspaceIdMembers` | read |
| `admin_list_mcps` | `getAdminMcps` | read |
| `admin_get_mcp` | `getAdminMcpsByMcpId` | read |
| `admin_list_mcp_events` | `getAdminMcpsByMcpIdEvents` | read |
| `admin_preflight_mcp` | `postAdminMcpsByMcpIdPreflight` | read |
| `admin_test_mcp` | `postAdminMcpsByMcpIdTest` | read |
| `admin_list_agents` | `getAdminAgents` | read |
| `admin_get_agent` | `getAdminAgentsByAgentId` | read |
| `admin_preview_agent_tools` | `getAdminAgentsByAgentIdTools` | read |
| `list_my_agents` | `getUserAgents` | read |
| `get_my_agent` | `getUserAgentsByAgentId` | read |
| `admin_list_policies` | `getAdminPolicies` | read |
| `admin_get_policy` | `getAdminPoliciesByPolicyId` | read |
| `admin_list_groups` | `getAdminGroups` | read |
| `admin_get_group` | `getAdminGroupsByGroupId` | read |
| `admin_list_group_members` | `getAdminGroupsByGroupIdMembers` | read |
| `admin_list_skill_catalogs` | `getAdminSkills` | read |
| `admin_list_skill_sources` | `getAdminSkillsSources` | read |
| `admin_get_skill_source` | `getAdminSkillsSourcesBySourceId` | read |
| `admin_list_skill_source_revisions` | `getAdminSkillsSourcesBySourceIdRevisions` | read |
| `admin_get_skill_entry` | `getAdminSkillsByEntryId` | read |
| `admin_list_audit` | `getAdminAudit` | read |
| `admin_audit_columns` | `getAdminAuditColumns` | read |
| `admin_cache_stats` | `getAdminCache` | read |
| `create_workspace` | `postWorkspaces` | write |
| `share_workspace_group` | `postWorkspacesByWorkspaceIdGroups` | write |
| `unshare_workspace_group` | `deleteWorkspacesByWorkspaceIdGroupsByGroupId` | write (destructive) |
| `add_workspace_member` | `postWorkspacesByWorkspaceIdMembers` | write |
| `update_workspace_member` | `patchWorkspacesByWorkspaceIdMembersByUserId` | write |
| `remove_workspace_member` | `deleteWorkspacesByWorkspaceIdMembersByUserId` | write (destructive) |
| `transfer_workspace_ownership` | `postWorkspacesByWorkspaceIdTransfer` | write (destructive) |
| `admin_create_workspace` | `postAdminWorkspaces` | write |
| `admin_update_workspace` | `putAdminWorkspacesByWorkspaceId` | write |
| `admin_delete_workspace` | `deleteAdminWorkspacesByWorkspaceId` | write (destructive) |
| `admin_add_workspace_member` | `postAdminWorkspacesByWorkspaceIdMembers` | write |
| `admin_update_workspace_member` | `patchAdminWorkspacesByWorkspaceIdMembersByUserId` | write |
| `admin_remove_workspace_member` | `deleteAdminWorkspacesByWorkspaceIdMembersByUserId` | write (destructive) |
| `admin_create_policy` | `postAdminPolicies` | write |
| `admin_update_policy` | `putAdminPoliciesByPolicyId` | write |
| `admin_update_policy_permissions` | `putAdminPoliciesByPolicyIdPermissions` | write |
| `admin_delete_policy` | `deleteAdminPoliciesByPolicyId` | write (destructive) |

List tools return a uniform envelope: `items`, `total_count`,
`returned_count`, `has_more`, `next_page`, `request_id` and `meta` (extra
top-level API fields). Server-side `limit`/`offset` are used where the public
operation supports them; otherwise the full list is fetched and the page is
sliced locally.

## Errors

Codes: `INVALID_INPUT`, `AUTH_FAILED`, `FORBIDDEN`, `NOT_FOUND`, `CONFLICT`,
`RATE_LIMITED`, `UPSTREAM_ERROR`, `READ_ONLY`, `CONFIRMATION_REQUIRED`,
`CONFIG_ERROR`, `INTERNAL_ERROR`. The gateway's problem `code`, field
`errors`, `blockers` and `request_id` are preserved in the message after
redaction. Golden snapshots pin the mapping.

## Development

```bash
uv lock --check
uv sync --frozen --group dev
uv run ruff check .
uv run ruff format --check .
uv run mypy src
uv run pytest -q
uv build
```

Integration tests are opt-in and need a live seeded gateway (Postgres,
ClickHouse and Docker for the full stack):

```bash
uv run python evals/seed.py          # prints the seeded workspace name
MCP_GATEWAY_INTEGRATION=1 MCP_GATEWAY_URL=... MCP_GATEWAY_API_TOKEN=... uv run pytest -q -m integration
```

`tests/golden/*.json` are deterministic; regenerate after an intentional tool
surface change with `uv run python tests/test_golden_parity.py`.

## Docker

The image is digest-pinned and runs as a non-root user. Build from the
repository root (the context must include `clients/python`):

```bash
docker build -f docker/gateway-admin-mcp.Dockerfile -t mcp-gateway-admin-mcp:dev .
```

The GHCR workflow is tag-gated and operator-gated; nothing is published by
this change and no catalog entry exists.

## License

MIT.
