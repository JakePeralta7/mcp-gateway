---
title: "Users, groups & sharing"
section: "Security"
order: 15
---

# Users, groups & workspace sharing

The gateway has two kinds of identities and a role-based model for who can use
(or change) a workspace.

## Identities

| Identity | How it is created | Used for |
| --- | --- | --- |
| **Admin user** (`AdminUser`) | One-time bootstrap (`POST /api/admin/bootstrap`) | Signing in to the admin UI |
| **User** (`User`) | Auto-provisioned on first OIDC login | Workspace membership and agent ownership |

Admins are superusers: they bypass every workspace-role check and see all
workspaces. OIDC users only see workspaces they are a member of.

### Managing users

Admins manage OIDC users under **Users** in the UI; routes are in the
[API reference](../api.md#users-and-groups). Users appear after their first OIDC
login — there is no create-user endpoint. Grant access by adding them to a
workspace or group. Disabling a user revokes active sessions (`403
user_disabled`). Logins, failed logins, and logouts are audited as `user_login`,
`user_login_failed`, and `user_logout`.

### Creating workspaces

Any enabled OIDC user can create a workspace from **Workspaces → Create
workspace** or `POST /api/workspaces`. The creator receives the workspace
`owner` role immediately and can invite users, share groups, and transfer
ownership. Superadmins continue to use `/api/admin/workspaces` for global
workspace management; global deletion, workspace rename, MCP lifecycle,
policy CRUD, cache flushing, and ad-hoc audit SQL remain superadmin-only.

## Groups (teams)

A **group** is a named collection of users. Groups are globally unique by both
`name` and `slug`. Sharing a workspace with a group grants every current and
future group member access, so onboarding is a single add-to-group operation.

Admins manage groups under **Groups** in the UI; routes are in the
[API reference](../api.md#users-and-groups). Group roles are `owner` and
`member`.

Group membership is **denormalized** into workspace memberships: when a user
joins a group that is shared with a workspace, a `WorkspaceMember` row tagged
with `source_group_id` is created for each share. Removing the user from the
group removes only those group-sourced rows. An **individual** membership
(`source_group_id IS NULL`) always takes precedence and is never overwritten
or removed by group syncing.

The **Manage access** dialog labels group-sourced memberships with their group
name and makes their role/remove controls read-only: change the group share or
the group membership instead. The API rejects individual edits to those rows
with `400`.

## Workspace roles

Each workspace membership carries one of three roles, ordered
`owner > admin > member`. Do not confuse a **workspace admin** with a
**superadmin**: the former is a per-workspace membership role, the latter is a
global `AdminUser` account (`role: "admin"` in `/api/me`).

| Action | `owner` | `admin` | `member` |
| --- | --- | --- | --- |
| View workspace resources and audit logs | ✅ | ✅ | ✅ |
| Create/update/delete/rotate own agents (user API) | ✅ | ✅ | ❌ |
| Invite users / share with groups | ✅ | ✅ | ❌ |
| Change member roles | ✅ | ✅ (not to `owner`) | ❌ |
| Grant the `owner` role | ✅ | ❌ | ❌ |
| Transfer ownership | ✅ | ❌ | ❌ |
| Delete workspace | ❌ | ❌ | ❌ (superadmin only) |

`admin` and `owner` have the same day-to-day powers. `owner` is the accountability
anchor: the last owner cannot be demoted or removed, and only an owner can grant
`owner` or transfer ownership. Only a superadmin can delete a workspace.
Superadmins bypass all checks. Agent self-service covers only agents owned by the caller; MCP lifecycle,
policy CRUD, cache flushing, and ad-hoc audit SQL remain superadmin-only.

## Read-only resource access

Any workspace member can inspect that workspace's resources and audit rows via
the workspace-scoped routes in the
[API reference](../api.md#workspaces). A non-member gets `403`. The audit route
takes the admin filters except `workspace_id`: the path ID is the sole scope, so
a caller cannot widen the query to another workspace.

## Self-service sharing

Owners and admins can invite users, share groups, and change roles from
**Manage access** on the Workspaces page, without a superadmin. Only owners may
grant `owner` or transfer ownership (the transfer makes the target the owner and
demotes the previous owner to admin); superadmins bypass the role check.
Regular users see only their workspaces; superadmins see all of them. Routes are
in the [API reference](../api.md#workspaces). Membership changes are written to
the [audit log](../operations/observability.md).

### Audit operations

| Operation | Dataset | Actor |
|-----------|---------|-------|
| `user_updated`, `user_deleted` | `user_change` | admin |
| `group_created`, `group_updated`, `group_deleted` | `group_change` | admin |
| `group_member_added`, `group_member_updated`, `group_member_removed` | `group_change` | admin |
| `workspace_member_added`, `workspace_member_updated`, `workspace_member_removed` | `workspace_change` | admin or user |
| `workspace_group_shared`, `workspace_group_unshared` | `workspace_change` | admin or user |
| `workspace_ownership_transferred` | `workspace_change` | admin or user |
| `agent_created`, `agent_updated`, `agent_deleted`, `agent_key_rotated` (user-scoped) | `agent_change` | user |

User-scoped mutations use `actor_type=user`; superadmin mutations use
`actor_type=admin`. Every operation is registered in `DATASETS`
(`src/mcp_gateway/audit/schema.py`), so none land in `unknown`.

Workspace and group `name` and `slug` are each globally unique (database
`UNIQUE` constraints).
