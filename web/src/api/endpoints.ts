import { apiFetch } from "./client";
import type {
  AdminUserOut,
  AgentCreateOut,
  AgentIn,
  AgentOut,
  AgentPermissionPreview,
  AuditFilter,
  AuditQueryResponse,
  AuditResponse,
  BootstrapStatusOut,
  CacheStats,
  CatalogListOut,
  CatalogMutationOut,
  CompleteSetupIn,
  CompleteSetupOut,
  ConfigListOut,
  ConfigUpdateOut,
  ContainerLogsResult,
  GroupIn,
  GroupMemberIn,
  GroupMemberOut,
  GroupOut,
  HealthOut,
  InvitableUserOut,
  McpCatalogEntryOut,
  McpConnectionEventOut,
  McpIn,
  McpOut,
  McpPreflightResult,
  McpReconnectResult,
  McpTestResult,
  PolicyIn,
  PolicyOut,
  PullImageResult,
  SessionUserOut,
  SettingIn,
  SettingOut,
  SetupStatusOut,
  ShareGroupIn,
  TrustedCADetailOut,
  TrustedCAIn,
  TrustedCAOut,
  UserDetailOut,
  UserOut,
  UserUpdateIn,
  UserWorkspaceMembership,
  WorkspaceIn,
  WorkspaceMemberOut,
  WorkspaceOut,
} from "./types";

export async function bootstrapStatus(): Promise<BootstrapStatusOut> {
  return apiFetch("/api/admin/bootstrap-status");
}

export async function setupStatus(): Promise<SetupStatusOut> {
  return apiFetch("/api/setup/status");
}

export async function completeSetup(body: CompleteSetupIn): Promise<CompleteSetupOut> {
  return apiFetch("/api/setup/complete", {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export async function bootstrap(
  username: string,
  password: string,
  setupToken?: string,
): Promise<AdminUserOut> {
  return apiFetch("/api/admin/bootstrap", {
    method: "POST",
    body: JSON.stringify({ username, password, setup_token: setupToken }),
  });
}

export async function login(login: string, password: string): Promise<void> {
  return apiFetch("/api/auth/login", {
    method: "POST",
    body: JSON.stringify({ login, password }),
  });
}

export async function logout(): Promise<void> {
  return apiFetch("/api/auth/logout", { method: "POST" });
}

export async function me(): Promise<SessionUserOut> {
  return apiFetch("/api/me");
}

export async function oidcConfig(): Promise<{ enabled: boolean }> {
  return apiFetch("/api/auth/oidc/config");
}

export async function health(): Promise<HealthOut> {
  return apiFetch("/api/health");
}

export async function listWorkspaces(): Promise<WorkspaceOut[]> {
  return apiFetch("/api/admin/workspaces");
}

export async function createWorkspace(body: WorkspaceIn): Promise<WorkspaceOut> {
  return apiFetch("/api/admin/workspaces", { method: "POST", body: JSON.stringify(body) });
}

export async function getWorkspace(id: number): Promise<WorkspaceOut> {
  return apiFetch(`/api/admin/workspaces/${id}`);
}

export async function updateWorkspace(id: number, body: WorkspaceIn): Promise<WorkspaceOut> {
  return apiFetch(`/api/admin/workspaces/${id}`, { method: "PUT", body: JSON.stringify(body) });
}

export async function deleteWorkspace(id: number): Promise<void> {
  return apiFetch(`/api/admin/workspaces/${id}`, { method: "DELETE" });
}

export async function listMcps(workspaceId: number): Promise<McpOut[]> {
  return apiFetch(`/api/admin/mcps?workspace_id=${workspaceId}`);
}

export async function createMcp(body: McpIn): Promise<McpOut> {
  return apiFetch("/api/admin/mcps", { method: "POST", body: JSON.stringify(body) });
}

export async function updateMcp(id: number, body: McpIn): Promise<McpOut> {
  return apiFetch(`/api/admin/mcps/${id}`, { method: "PUT", body: JSON.stringify(body) });
}

export async function deleteMcp(id: number): Promise<void> {
  return apiFetch(`/api/admin/mcps/${id}`, { method: "DELETE" });
}

export async function testMcp(id: number): Promise<McpTestResult> {
  return apiFetch(`/api/admin/mcps/${id}/test`, { method: "POST" });
}

export async function preflightMcp(id: number): Promise<McpPreflightResult> {
  return apiFetch(`/api/admin/mcps/${id}/preflight`, { method: "POST" });
}

export async function reconnectMcp(id: number): Promise<McpReconnectResult> {
  return apiFetch(`/api/admin/mcps/${id}/reconnect`, { method: "POST" });
}

export async function listMcpEvents(id: number, limit = 20): Promise<McpConnectionEventOut[]> {
  return apiFetch(`/api/admin/mcps/${id}/events?limit=${limit}`);
}

export async function pullMcpImage(id: number): Promise<PullImageResult> {
  return apiFetch(`/api/admin/mcps/${id}/pull-image`, { method: "POST" });
}

export async function containerLogs(id: number, tail = 200): Promise<ContainerLogsResult> {
  return apiFetch(`/api/admin/mcps/${id}/container-logs?tail=${tail}`);
}

export async function listMcpCatalog(): Promise<McpCatalogEntryOut[]> {
  return apiFetch("/api/admin/mcps/catalog");
}

export async function getMcpCatalogEntry(key: string): Promise<McpCatalogEntryOut> {
  return apiFetch(`/api/admin/mcps/catalog/${key}`);
}

// --- Admin catalog management (Postgres-backed) ---

export async function listAdminCatalog(): Promise<CatalogListOut> {
  return apiFetch("/api/admin/mcp-catalog");
}

export async function createCatalogEntry(
  entry: McpCatalogEntryOut,
  expectedRevision: number,
): Promise<CatalogMutationOut> {
  const query = `?expected_revision=${expectedRevision}`;
  return apiFetch(`/api/admin/mcp-catalog${query}`, {
    method: "POST",
    body: JSON.stringify(entry),
  });
}

export async function updateCatalogEntry(
  key: string,
  entry: McpCatalogEntryOut,
  expectedRevision: number,
): Promise<CatalogMutationOut> {
  const query = `?expected_revision=${expectedRevision}`;
  return apiFetch(`/api/admin/mcp-catalog/${encodeURIComponent(key)}${query}`, {
    method: "PUT",
    body: JSON.stringify(entry),
  });
}

export async function deleteCatalogEntry(key: string, expectedRevision: number): Promise<void> {
  const query = `?expected_revision=${expectedRevision}`;
  return apiFetch(`/api/admin/mcp-catalog/${encodeURIComponent(key)}${query}`, {
    method: "DELETE",
  });
}

export async function reloadCatalog(): Promise<{ revision: number }> {
  return apiFetch("/api/admin/mcp-catalog/reload", { method: "POST" });
}

export async function listPolicies(workspaceId: number): Promise<PolicyOut[]> {
  return apiFetch(`/api/admin/policies?workspace_id=${workspaceId}`);
}

export async function createPolicy(body: PolicyIn): Promise<PolicyOut> {
  return apiFetch("/api/admin/policies", { method: "POST", body: JSON.stringify(body) });
}

export async function updatePolicy(id: number, body: PolicyIn): Promise<PolicyOut> {
  return apiFetch(`/api/admin/policies/${id}`, { method: "PUT", body: JSON.stringify(body) });
}

export async function deletePolicy(id: number): Promise<void> {
  return apiFetch(`/api/admin/policies/${id}`, { method: "DELETE" });
}

export async function listAgents(workspaceId: number): Promise<AgentOut[]> {
  return apiFetch(`/api/admin/agents?workspace_id=${workspaceId}`);
}

export async function createAgent(body: AgentIn): Promise<AgentCreateOut> {
  return apiFetch("/api/admin/agents", {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export async function updateAgent(id: number, body: AgentIn): Promise<AgentOut> {
  return apiFetch(`/api/admin/agents/${id}`, { method: "PUT", body: JSON.stringify(body) });
}

export async function deleteAgent(id: number): Promise<void> {
  return apiFetch(`/api/admin/agents/${id}`, { method: "DELETE" });
}

export async function rotateAgentKey(id: number): Promise<AgentCreateOut> {
  return apiFetch(`/api/admin/agents/${id}/rotate-key`, { method: "POST" });
}

export async function agentToolsPreview(id: number): Promise<AgentPermissionPreview[]> {
  return apiFetch(`/api/admin/agents/${id}/tools`);
}

export async function listAudit(filter: AuditFilter): Promise<AuditResponse> {
  const params = new URLSearchParams();
  if (filter.actor_type) params.set("actor_type", filter.actor_type);
  if (filter.actor_id) params.set("actor_id", filter.actor_id);
  if (filter.operation) params.set("operation", filter.operation);
  if (filter.dataset) params.set("dataset", filter.dataset);
  if (filter.category) params.set("category", filter.category);
  if (filter.action) params.set("action", filter.action);
  if (filter.tool) params.set("tool", filter.tool);
  if (filter.mcp_id !== undefined) params.set("mcp_id", String(filter.mcp_id));
  if (filter.workspace_id !== undefined) params.set("workspace_id", String(filter.workspace_id));
  if (filter.status) params.set("status", filter.status);
  if (filter.severity) params.set("severity", filter.severity);
  if (filter.ts_from !== undefined) params.set("ts_from", String(filter.ts_from));
  if (filter.ts_to !== undefined) params.set("ts_to", String(filter.ts_to));
  params.set("limit", String(filter.limit));
  params.set("offset", String(filter.offset));
  return apiFetch(`/api/admin/audit?${params}`);
}

export async function executeAuditQuery(query: string): Promise<AuditQueryResponse> {
  return apiFetch("/api/admin/audit/query", {
    method: "POST",
    body: JSON.stringify({ query }),
  });
}

export async function getAuditColumns(): Promise<{
  columns: Array<{ name: string; type: string; description: string }>;
}> {
  return apiFetch("/api/admin/audit/columns");
}

export async function cacheStats(workspaceId: number): Promise<CacheStats> {
  return apiFetch(`/api/admin/cache?workspace_id=${workspaceId}`);
}

export async function flushCache(workspaceId: number): Promise<{ cleared: number }> {
  return apiFetch(`/api/admin/cache?workspace_id=${workspaceId}`, { method: "DELETE" });
}

export async function listTrustedCAs(): Promise<TrustedCAOut[]> {
  return apiFetch("/api/admin/settings/trusted-cas");
}

export async function getTrustedCA(id: number): Promise<TrustedCADetailOut> {
  return apiFetch(`/api/admin/settings/trusted-cas/${id}`);
}

export async function createTrustedCA(body: TrustedCAIn): Promise<TrustedCAOut> {
  return apiFetch("/api/admin/settings/trusted-cas", {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export async function deleteTrustedCA(id: number): Promise<void> {
  return apiFetch(`/api/admin/settings/trusted-cas/${id}`, { method: "DELETE" });
}

export async function listUsers(): Promise<UserOut[]> {
  return apiFetch("/api/admin/users");
}

export async function getUser(id: number): Promise<UserDetailOut> {
  return apiFetch(`/api/admin/users/${id}`);
}

export async function updateUser(id: number, body: UserUpdateIn): Promise<UserDetailOut> {
  return apiFetch(`/api/admin/users/${id}`, {
    method: "PATCH",
    body: JSON.stringify(body),
  });
}

export async function deleteUser(id: number): Promise<void> {
  return apiFetch(`/api/admin/users/${id}`, { method: "DELETE" });
}

export async function listUserWorkspaces(id: number): Promise<UserWorkspaceMembership[]> {
  return apiFetch(`/api/admin/users/${id}/workspaces`);
}

// --- Groups ---

export async function listGroups(): Promise<GroupOut[]> {
  return apiFetch("/api/admin/groups");
}

export async function createGroup(body: GroupIn): Promise<GroupOut> {
  return apiFetch("/api/admin/groups", { method: "POST", body: JSON.stringify(body) });
}

export async function getGroup(id: number): Promise<GroupOut> {
  return apiFetch(`/api/admin/groups/${id}`);
}

export async function updateGroup(id: number, body: GroupIn): Promise<GroupOut> {
  return apiFetch(`/api/admin/groups/${id}`, {
    method: "PUT",
    body: JSON.stringify(body),
  });
}

export async function deleteGroup(id: number): Promise<void> {
  return apiFetch(`/api/admin/groups/${id}`, { method: "DELETE" });
}

export async function listGroupMembers(groupId: number): Promise<GroupMemberOut[]> {
  return apiFetch(`/api/admin/groups/${groupId}/members`);
}

export async function addGroupMember(
  groupId: number,
  body: GroupMemberIn,
): Promise<GroupMemberOut> {
  return apiFetch(`/api/admin/groups/${groupId}/members`, {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export async function updateGroupMember(
  groupId: number,
  userId: number,
  body: { role: "owner" | "member" },
): Promise<GroupMemberOut> {
  return apiFetch(`/api/admin/groups/${groupId}/members/${userId}`, {
    method: "PATCH",
    body: JSON.stringify(body),
  });
}

export async function removeGroupMember(groupId: number, userId: number): Promise<void> {
  return apiFetch(`/api/admin/groups/${groupId}/members/${userId}`, { method: "DELETE" });
}

// --- User-facing workspace membership ---

export async function listMyWorkspaces(): Promise<WorkspaceOut[]> {
  return apiFetch("/api/workspaces");
}

export async function createUserWorkspace(body: WorkspaceIn): Promise<WorkspaceOut> {
  return apiFetch("/api/workspaces", { method: "POST", body: JSON.stringify(body) });
}

export async function listInvitableUsers(workspaceId: number): Promise<InvitableUserOut[]> {
  return apiFetch(`/api/workspaces/${workspaceId}/invitable-users`);
}

export async function listInvitableGroups(workspaceId: number): Promise<GroupOut[]> {
  return apiFetch(`/api/workspaces/${workspaceId}/invitable-groups`);
}

// --- User-facing read-only workspace resources ---

export async function listUserMcpCatalog(workspaceId: number): Promise<McpCatalogEntryOut[]> {
  // The catalog is global; the workspace-scoped route gates access by membership.
  return apiFetch(`/api/workspaces/${workspaceId}/mcp-catalog`);
}

export async function listUserMcps(workspaceId: number): Promise<McpOut[]> {
  return apiFetch(`/api/workspaces/${workspaceId}/mcps`);
}

export async function listUserAgents(workspaceId: number): Promise<AgentOut[]> {
  return apiFetch(`/api/workspaces/${workspaceId}/agents`);
}

export async function createUserAgent(body: AgentIn): Promise<AgentCreateOut> {
  return apiFetch("/api/user/agents", {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export async function updateUserAgent(id: number, body: AgentIn): Promise<AgentOut> {
  return apiFetch(`/api/user/agents/${id}`, {
    method: "PUT",
    body: JSON.stringify(body),
  });
}

export async function deleteUserAgent(id: number): Promise<void> {
  return apiFetch(`/api/user/agents/${id}`, { method: "DELETE" });
}

export async function rotateUserAgentKey(id: number): Promise<AgentCreateOut> {
  return apiFetch(`/api/user/agents/${id}/rotate-key`, { method: "POST" });
}

export async function listUserPolicies(workspaceId: number): Promise<PolicyOut[]> {
  return apiFetch(`/api/workspaces/${workspaceId}/policies`);
}

export async function userCacheStats(workspaceId: number): Promise<CacheStats> {
  return apiFetch(`/api/workspaces/${workspaceId}/cache/stats`);
}

export async function listUserAudit(filter: AuditFilter): Promise<AuditResponse> {
  const params = new URLSearchParams();
  if (filter.operation) params.set("operation", filter.operation);
  if (filter.status) params.set("status", filter.status);
  if (filter.severity) params.set("severity", filter.severity);
  if (filter.dataset) params.set("dataset", filter.dataset);
  if (filter.category) params.set("category", filter.category);
  if (filter.action) params.set("action", filter.action);
  if (filter.mcp_id !== undefined) params.set("mcp_id", String(filter.mcp_id));
  if (filter.tool) params.set("tool", filter.tool);
  if (filter.ts_from !== undefined) params.set("ts_from", String(filter.ts_from));
  if (filter.ts_to !== undefined) params.set("ts_to", String(filter.ts_to));
  params.set("limit", String(filter.limit));
  params.set("offset", String(filter.offset));
  return apiFetch(`/api/workspaces/${filter.workspace_id}/audit?${params}`);
}

export async function listWorkspaceMembers(workspaceId: number): Promise<WorkspaceMemberOut[]> {
  return apiFetch(`/api/workspaces/${workspaceId}/members`);
}

export async function addWorkspaceMember(
  workspaceId: number,
  body: { user_id: number; role: "owner" | "admin" | "member" },
): Promise<WorkspaceMemberOut> {
  return apiFetch(`/api/workspaces/${workspaceId}/members`, {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export async function updateWorkspaceMemberRole(
  workspaceId: number,
  userId: number,
  body: { role: "owner" | "admin" | "member" },
): Promise<WorkspaceMemberOut> {
  return apiFetch(`/api/workspaces/${workspaceId}/members/${userId}`, {
    method: "PATCH",
    body: JSON.stringify(body),
  });
}

export async function removeWorkspaceMember(workspaceId: number, userId: number): Promise<void> {
  return apiFetch(`/api/workspaces/${workspaceId}/members/${userId}`, { method: "DELETE" });
}

export async function listWorkspaceGroups(workspaceId: number): Promise<GroupOut[]> {
  return apiFetch(`/api/workspaces/${workspaceId}/groups`);
}

export async function shareWorkspaceGroup(
  workspaceId: number,
  body: ShareGroupIn,
): Promise<GroupOut> {
  return apiFetch(`/api/workspaces/${workspaceId}/groups`, {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export async function unshareWorkspaceGroup(workspaceId: number, groupId: number): Promise<void> {
  return apiFetch(`/api/workspaces/${workspaceId}/groups/${groupId}`, { method: "DELETE" });
}

export async function transferWorkspaceOwnership(
  workspaceId: number,
  newOwnerId: number,
): Promise<void> {
  return apiFetch(`/api/workspaces/${workspaceId}/transfer`, {
    method: "POST",
    body: JSON.stringify({ new_owner_id: newOwnerId }),
  });
}

export async function listSettings(): Promise<SettingOut[]> {
  return apiFetch("/api/admin/settings");
}

export async function getSetting(key: string): Promise<SettingOut> {
  return apiFetch(`/api/admin/settings/${encodeURIComponent(key)}`);
}

export async function updateSetting(key: string, body: SettingIn): Promise<SettingOut> {
  return apiFetch(`/api/admin/settings/${encodeURIComponent(key)}`, {
    method: "PUT",
    body: JSON.stringify(body),
  });
}

// --- DB-backed application config (single source of truth) ---

export async function listConfig(): Promise<ConfigListOut> {
  return apiFetch("/api/admin/config");
}

export async function updateConfig(body: {
  changes: Record<string, unknown>;
  expected_revision: number;
}): Promise<ConfigUpdateOut> {
  return apiFetch("/api/admin/config", {
    method: "PUT",
    body: JSON.stringify(body),
  });
}

export async function setConfigSecret(
  key: string,
  value: string,
  expectedRevision: number,
): Promise<ConfigUpdateOut> {
  return apiFetch(`/api/admin/config/secrets/${encodeURIComponent(key)}`, {
    method: "PUT",
    body: JSON.stringify({ value, expected_revision: expectedRevision }),
  });
}

export async function clearConfigSecret(
  key: string,
  expectedRevision: number,
): Promise<ConfigUpdateOut> {
  const query = `?expected_revision=${encodeURIComponent(expectedRevision)}`;
  return apiFetch(`/api/admin/config/secrets/${encodeURIComponent(key)}${query}`, {
    method: "DELETE",
  });
}

export async function reloadConfig(): Promise<{ revision: number }> {
  return apiFetch("/api/admin/config/reload", { method: "POST" });
}
