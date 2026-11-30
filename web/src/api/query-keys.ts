/**
 * Single owner for TanStack Query cache keys.
 *
 * Domain hooks own fetching and invalidation, but every literal key is
 * declared here so a resource has one invalidation target. `pnpm check:api`
 * rejects ad-hoc `queryKey` literals elsewhere in the app.
 */
import type { AuditFilter } from "./types";

export const QUERY_KEYS = {
  bootstrapStatus: ["bootstrap", "status"] as const,
  setupStatus: ["setup", "status"] as const,
  me: ["me"] as const,
  health: ["health"] as const,
  workspaces: ["workspaces"] as const,
  myWorkspaces: ["workspaces", "me"] as const,
  mcps: (workspaceId: number) => ["mcps", workspaceId] as const,
  adminMcps: (workspaceId: number) => ["mcps", workspaceId, "admin"] as const,
  mcpEvents: (id: number) => ["mcps", id, "events"] as const,
  mcpEventsNone: ["mcps", "events", "none"] as const,
  mcpLogs: (id: number | null) => ["mcps", id, "logs"] as const,
  mcpCatalog: ["mcp", "catalog"] as const,
  adminCatalog: ["mcp", "catalog", "admin"] as const,
  mcpCatalogEntries: (scope: "global" | number) => ["mcp", "catalog", "entries", scope] as const,
  policies: (workspaceId: number) => ["policies", workspaceId] as const,
  adminPolicies: (workspaceId: number) => ["policies", workspaceId, "admin"] as const,
  agents: (workspaceId: number) => ["agents", workspaceId] as const,
  adminAgents: (workspaceId: number) => ["agents", workspaceId, "admin"] as const,
  audit: (filter: AuditFilter) => ["audit", filter] as const,
  adminAudit: (filter: AuditFilter) => ["audit", filter, "admin"] as const,
  auditUser: (filter: AuditFilter) => ["audit", "user", filter] as const,
  auditInfinite: (filter: AuditFilter) => ["audit", "infinite", filter] as const,
  auditColumns: ["audit", "columns"] as const,
  cache: (workspaceId: number) => ["cache", "stats", workspaceId] as const,
  adminCache: (workspaceId: number) => ["cache", "stats", workspaceId, "admin"] as const,
  trustedCAs: ["trusted-cas"] as const,
  users: ["users"] as const,
  user: (id: number) => ["users", id] as const,
  userNone: ["users", "none"] as const,
  userWorkspaces: (id: number) => ["users", id, "workspaces"] as const,
  userWorkspacesNone: ["users", "none", "workspaces"] as const,
  groups: ["groups"] as const,
  group: (id: number) => ["groups", id] as const,
  groupNone: ["groups", "none"] as const,
  groupMembers: (id: number) => ["groups", id, "members"] as const,
  groupMembersNone: ["groups", "none", "members"] as const,
  workspaceMembers: (id: number) => ["workspaces", id, "members"] as const,
  workspaceMembersNone: ["workspaces", "none", "members"] as const,
  workspaceGroups: (id: number) => ["workspaces", id, "groups"] as const,
  workspaceGroupsNone: ["workspaces", "none", "groups"] as const,
  invitableUsers: (id: number) => ["workspaces", id, "invitable-users"] as const,
  invitableUsersNone: ["workspaces", "none", "invitable-users"] as const,
  invitableGroups: (id: number) => ["workspaces", id, "invitable-groups"] as const,
  invitableGroupsNone: ["workspaces", "none", "invitable-groups"] as const,
  oidcConfig: ["oidc-config"] as const,
  settings: ["settings"] as const,
  config: ["config"] as const,
  skillCatalog: ["skills", "catalog"] as const,
} as const;
