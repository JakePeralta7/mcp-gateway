# API reference

All admin endpoints use the session cookie and return JSON. The interactive
OpenAPI UI is at `/api/swagger` (ReDoc at `/api/redoc`); the schema is at
`/openapi.json`.

## Authentication and session

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/admin/bootstrap-status` | Whether first-run bootstrap and setup are needed |
| `POST` | `/api/admin/bootstrap` | Atomically create the first admin user and start a session |
| `GET` | `/api/setup/status` | Setup wizard state |
| `POST` | `/api/setup/complete` | Mark first-run setup complete (admin only) |
| `POST` | `/api/auth/login` | Start an admin session |
| `POST` | `/api/auth/logout` | End the session |
| `GET` | `/api/me` | Current session user |
| `GET` | `/api/auth/oidc/config` | OIDC availability |
| `GET` | `/api/auth/oidc/login` | Start OIDC login |
| `GET` | `/api/auth/oidc/callback` | OIDC callback |

## Health

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/healthz` | Liveness |
| `GET` | `/api/health` | Status plus per-MCP manager state |
| `GET` | `/metrics` | Prometheus metrics (unauthenticated) |

## Users and groups

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/admin/users` | List users (`enabled` filter) |
| `GET` | `/api/admin/users/{id}` | User detail with workspace memberships |
| `PATCH` | `/api/admin/users/{id}` | Update `enabled`, `display_name`, `email` |
| `DELETE` | `/api/admin/users/{id}` | Delete a user and its memberships |
| `GET` | `/api/admin/users/{id}/workspaces` | Workspaces the user belongs to |
| `GET` / `POST` | `/api/admin/groups` | List / create groups |
| `GET` / `PUT` / `DELETE` | `/api/admin/groups/{id}` | Read / update / delete a group |
| `GET` / `POST` | `/api/admin/groups/{id}/members` | List / add members (`owner` or `member`) |
| `PATCH` / `DELETE` | `/api/admin/groups/{id}/members/{user_id}` | Change role / remove a member |

Users appear after their first OIDC login; there is no create-user endpoint.
See [Users, groups & sharing](security/users-groups-sharing.md) for roles and
group-sync semantics.

## Workspaces

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` / `POST` | `/api/admin/workspaces` | List / create |
| `GET` / `PUT` / `DELETE` | `/api/admin/workspaces/{id}` | Read / update / delete |
| `GET` / `POST` | `/api/admin/workspaces/{id}/members` | List / add members |
| `PATCH` / `DELETE` | `/api/admin/workspaces/{id}/members/{user_id}` | Update / remove |

User-scoped workspace routes (OIDC session or superadmin):

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/workspaces` | Workspaces visible to the caller |
| `POST` | `/api/workspaces` | Create a workspace owned by the OIDC user |
| `GET` | `/api/workspaces/{id}` | Workspace detail |
| `GET` | `/api/workspaces/{id}/members` | List members |
| `GET` | `/api/workspaces/{id}/invitable-users` | Users available to invite |
| `GET` | `/api/workspaces/{id}/invitable-groups` | Groups available to share |
| `POST` | `/api/workspaces/{id}/members` | Invite a user |
| `PATCH` / `DELETE` | `/api/workspaces/{id}/members/{user_id}` | Change role / remove |
| `GET` | `/api/workspaces/{id}/groups` | Groups shared with the workspace |
| `POST` | `/api/workspaces/{id}/groups` | Share a group |
| `DELETE` | `/api/workspaces/{id}/groups/{group_id}` | Stop sharing |
| `POST` | `/api/workspaces/{id}/transfer` | Transfer ownership |

Read-only workspace views (workspace `member` or higher):

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/workspaces/{id}/mcp-catalog` | Catalog entries |
| `GET` | `/api/workspaces/{id}/mcps` | Configured MCPs (secrets redacted) |
| `GET` | `/api/workspaces/{id}/agents` | Agents (no plaintext keys) |
| `GET` | `/api/workspaces/{id}/policies` | Policies and permissions |
| `GET` | `/api/workspaces/{id}/cache/stats` | Cached entry count plus hit/miss counters |
| `GET` | `/api/workspaces/{id}/audit` | Workspace-scoped audit rows |

The audit route takes the admin filters except `workspace_id`; the path ID is
the only scope. Ad-hoc SQL (`POST /api/admin/audit/query`) is admin-only.

## MCPs

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/admin/mcps?workspace_id=` | List configured MCPs |
| `POST` | `/api/admin/mcps` | Create from the catalog |
| `GET` / `PUT` / `DELETE` | `/api/admin/mcps/{id}` | Read / update / delete |
| `GET` | `/api/admin/mcps/catalog` | Catalog entries available for new MCPs |
| `GET` | `/api/admin/mcps/catalog/{key}` | One catalog entry |
| `GET` | `/api/admin/mcp-catalog` | Admin catalog entries + revision |
| `POST` | `/api/admin/mcp-catalog` | Create a catalog entry |
| `PUT` | `/api/admin/mcp-catalog/{key}` | Update a catalog entry |
| `DELETE` | `/api/admin/mcp-catalog/{key}` | Delete (tombstone) an entry |
| `POST` | `/api/admin/mcp-catalog/reload` | Reload the catalog snapshot |
| `GET` | `/api/admin/mcps/{id}/events` | Connection history |
| `POST` | `/api/admin/mcps/{id}/preflight` | Validate config and image |
| `POST` | `/api/admin/mcps/{id}/test` | Test-connect and list tools |
| `POST` | `/api/admin/mcps/{id}/reconnect` | Force reconciliation |
| `POST` | `/api/admin/mcps/{id}/pull-image` | Pull the image |
| `GET` | `/api/admin/mcps/{id}/container-logs` | Container logs |

Catalog mutations take an optional `expected_revision` query parameter;
a stale value returns `409`. Deleting an entry used by an MCP also returns `409`.

## Agents and policies

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` / `POST` | `/api/admin/agents?workspace_id=` | List / create agents |
| `GET` / `PUT` / `DELETE` | `/api/admin/agents/{id}` | Read / update / delete |
| `POST` | `/api/admin/agents/{id}/rotate-key` | Rotate the API key |
| `GET` | `/api/admin/agents/{id}/tools` | Effective tool grants |
| `GET` / `POST` | `/api/admin/policies?workspace_id=` | List / create policies |
| `GET` / `PUT` / `DELETE` | `/api/admin/policies/{id}` | Read / update / delete |
| `PUT` | `/api/admin/policies/{id}/permissions` | Replace permissions |
| `GET` | `/api/user/agents?workspace_id=` | List the caller's own agents in a workspace |
| `GET` / `PUT` / `DELETE` | `/api/user/agents/{id}` | Read / update / delete the caller's own agent |
| `POST` | `/api/user/agents/{id}/rotate-key` | Rotate the caller's own agent API key |

User-scoped agent mutations require workspace `admin` or `owner` role (superadmins
use `/api/admin/agents`). The caller is always the agent owner; `owner_user_id`
in the request body is ignored.

## Audit

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/admin/audit` | Query with filters (workspace, actor, operation, time range, etc.) |
| `GET` | `/api/admin/audit/columns` | Column name/type/description metadata |
| `POST` | `/api/admin/audit/query` | Read-only SQL over `audit_logs` |

Filters: `workspace_id`, `actor_type`, `actor_id`, `operation`, `status`, `severity`, `dataset`, `category`, `action`, `mcp_id`, `tool`, `ts_from`, `ts_to`, `limit`, `offset`.

Returns: `total`, `status_counts`, `items[]` with `summary` and raw `details`.

`POST /api/admin/audit/query` accepts `{"query": "SELECT ... FROM audit_logs ..."}`
and returns `{success, rows, count}`. It is admin-only and constrained: a single
`SELECT`/`WITH` statement, only the unqualified `audit_logs` table, no
`FORMAT`/`SETTINGS`/`INTO OUTFILE`, and a denylist of table functions (`url`,
`file`, `s3`, `remote`, …). User-supplied `LIMIT`/`OFFSET` and trailing comments
are rejected; the statement is always wrapped as
`SELECT * FROM (<validated query>) LIMIT 1000`. Keywords inside string literals
are data and remain valid. An unavailable audit store returns a typed `503`.

Audit rows retain the **complete tool-call arguments** in `details.arguments`.
They may contain secrets or personal data: restrict audit access to administrators,
use least-privilege ClickHouse roles, and apply your own retention policy outside
the gateway (see [Operations → Databases](operations/database.md)).

## Cache and configuration

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/admin/cache?workspace_id=` | Cache stats (entries, hits, misses) |
| `DELETE` | `/api/admin/cache?workspace_id=` | Flush a workspace cache |
| `GET` | `/api/admin/config` | List typed config entries, sections and global revision (secrets masked) |
| `PUT` | `/api/admin/config` | Atomically update one or more non-secret keys |
| `PUT` | `/api/admin/config/secrets/{key}` | Set/rotate an encrypted secret (write-only) |
| `DELETE` | `/api/admin/config/secrets/{key}` | Clear a secret |
| `POST` | `/api/admin/config/reload` | Force this replica to reload from the database |
| `GET` | `/api/admin/settings` | Compatibility view of four legacy runtime keys |
| `PUT` | `/api/admin/settings/{key}` | Compatibility write to the shared config store |
| `GET` / `POST` | `/api/admin/settings/trusted-cas` | List / add trusted CAs |
| `GET` / `DELETE` | `/api/admin/settings/trusted-cas/{id}` | Read / delete a trusted CA |

Every config write accepts an optional `expected_revision`; a stale value returns
409. Secret reads never return plaintext — only `configured` and a masked hint.
Changes are audited as `config_updated`, `config_secret_rotated` and
`config_reloaded`.
Trusted CA additions and removals are audited as `trusted_ca_created` and
`trusted_ca_deleted` (dataset `configuration_change`); certificate contents are
never written to the audit log, only the name and SHA-256 fingerprint.

## Approvals (HITL)

No session or API key — authenticated by HMAC token in query string.

| Method | Path | Purpose |
| --- | --- | --- |
| `POST` | `/api/approvals/{id}/approve` | Approve (`approved_by` body + `token` query) |
| `POST` | `/api/approvals/{id}/reject` | Reject (`rejected_by`, `rejection_reason` body + `token` query) |

See [Security → HITL approvals](security/approvals.md) for webhook payload and token details.

## Agent MCP endpoint

| Method | Path | Purpose |
| --- | --- | --- |
| `POST` / `GET` / `DELETE` | `/mcp/{agent_guid}` | Streamable HTTP MCP transport |

Unsupported methods return an MCP-level error and never fall through to the
frontend catch-all.

Auth: `Authorization: Bearer <api_key>` or OIDC token. Returns `401` with
RFC 9728 `WWW-Authenticate` challenge on failure.