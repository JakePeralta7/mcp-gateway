import { ApiError, apiFetch } from "./client";
import type {
  AdminUserOut,
  AgentCreateOut,
  AgentIn,
  AgentOut,
  AgentPermissionPreview,
  ApiTokenCreatedOut,
  ApiTokenCreateIn,
  ApiTokenOut,
  AuditColumnsResponse,
  AuditFilter,
  AuditQueryResponse,
  AuditResponse,
  BootstrapStatusOut,
  CacheStats,
  CatalogListOut,
  CatalogMutationOut,
  CatalogPromoteOut,
  CatalogRevisionDetailOut,
  CatalogRevisionListOut,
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
  McpToolsOut,
  PolicyIn,
  PolicyOut,
  PullImageResult,
  ReadinessLeg,
  ReadyzOut,
  SessionUserOut,
  SettingIn,
  SettingOut,
  SetupStatusOut,
  ShareGroupIn,
  SkillCatalogEntryIn,
  SkillCatalogEntryOut,
  SkillCatalogListOut,
  SkillCatalogMutationOut,
  SkillCatalogReloadOut,
  SkillSourceIn,
  SkillSourceListOut,
  SkillSourceOut,
  SkillSourceRevisionsOut,
  SkillSourceSyncOut,
  SkillSourceUpdate,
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

export async function bootstrapStatus(signal?: AbortSignal): Promise<BootstrapStatusOut> {
  return apiFetch("/api/admin/bootstrap-status", { signal });
}

export async function setupStatus(signal?: AbortSignal): Promise<SetupStatusOut> {
  return apiFetch("/api/setup/status", { signal });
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

export async function me(signal?: AbortSignal): Promise<SessionUserOut> {
  return apiFetch("/api/me", { signal });
}

export async function oidcConfig(signal?: AbortSignal): Promise<{ enabled: boolean }> {
  return apiFetch("/api/auth/oidc/config", { signal });
}

export async function health(signal?: AbortSignal): Promise<HealthOut> {
  return apiFetch("/api/health", { signal });
}

const READINESS_LEGS: ReadonlySet<string> = new Set(["ok", "unavailable", "not_configured"]);

function isReadinessLeg(value: unknown): value is ReadinessLeg {
  return typeof value === "string" && READINESS_LEGS.has(value);
}

/**
 * /readyz has no response model in OpenAPI, so the 503 payload is validated
 * field by field before it is treated as data. An intermediary (proxy, auth
 * gateway) can answer 503 with an unrelated body; that must stay an error
 * instead of reaching the renderer as a half-shaped ReadyzOut.
 */
function parseReadyzPayload(body: unknown): ReadyzOut | null {
  if (typeof body !== "object" || body === null) return null;
  const record = body as Record<string, unknown>;
  const checks = record.checks;
  if (typeof checks !== "object" || checks === null) return null;
  const legs = checks as Record<string, unknown>;
  if (
    !isReadinessLeg(legs.database) ||
    !isReadinessLeg(legs.manager) ||
    !isReadinessLeg(legs.audit)
  ) {
    return null;
  }
  if (record.status !== "ready" && record.status !== "not_ready") return null;
  return {
    status: record.status,
    ...(typeof record.reason === "string" ? { reason: record.reason } : {}),
    checks: { database: legs.database, manager: legs.manager, audit: legs.audit },
  };
}

/**
 * Gateway readiness probe. A 503 is a normal reportable outcome (the probe
 * answers with the same {status, reason, checks} payload as a 200), so it is
 * resolved as data; any other failure still rejects.
 */
export async function readyz(signal?: AbortSignal): Promise<ReadyzOut> {
  try {
    return await apiFetch("/readyz", { signal });
  } catch (error) {
    if (error instanceof ApiError && error.status === 503) {
      const payload = parseReadyzPayload(error.body);
      if (payload) return payload;
    }
    throw error;
  }
}

export async function listWorkspaces(signal?: AbortSignal): Promise<WorkspaceOut[]> {
  return apiFetch("/api/admin/workspaces", { signal });
}

export async function createWorkspace(body: WorkspaceIn): Promise<WorkspaceOut> {
  return apiFetch("/api/admin/workspaces", { method: "POST", body: JSON.stringify(body) });
}

export async function updateWorkspace(id: number, body: WorkspaceIn): Promise<WorkspaceOut> {
  return apiFetch(`/api/admin/workspaces/${id}`, { method: "PUT", body: JSON.stringify(body) });
}

export async function deleteWorkspace(id: number): Promise<void> {
  return apiFetch(`/api/admin/workspaces/${id}`, { method: "DELETE" });
}

export async function listMcps(workspaceId: number, signal?: AbortSignal): Promise<McpOut[]> {
  return apiFetch(`/api/admin/mcps?workspace_id=${workspaceId}`, { signal });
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

export async function listMcpEvents(
  id: number,
  limit = 20,
  signal?: AbortSignal,
): Promise<McpConnectionEventOut[]> {
  return apiFetch(`/api/admin/mcps/${id}/events?limit=${limit}`, { signal });
}

export interface McpToolsQuery {
  includeSchema?: boolean;
  tool?: string;
  limit?: number;
  offset?: number;
}

/** Bounded, admin-only inventory of one MCP's downstream tools. */
export async function listMcpTools(
  mcpId: number,
  options: McpToolsQuery = {},
  signal?: AbortSignal,
): Promise<McpToolsOut> {
  const params = new URLSearchParams();
  if (options.includeSchema) params.set("include_schema", "true");
  if (options.tool) params.set("tool", options.tool);
  if (options.limit != null) params.set("limit", String(options.limit));
  if (options.offset != null) params.set("offset", String(options.offset));
  return apiFetch(`/api/admin/mcps/${mcpId}/tools?${params.toString()}`, { signal });
}

export async function pullMcpImage(id: number): Promise<PullImageResult> {
  return apiFetch(`/api/admin/mcps/${id}/pull-image`, { method: "POST" });
}

export async function containerLogs(
  id: number,
  tail = 200,
  signal?: AbortSignal,
): Promise<ContainerLogsResult> {
  return apiFetch(`/api/admin/mcps/${id}/container-logs?tail=${tail}`, { signal });
}

export async function listMcpCatalog(signal?: AbortSignal): Promise<McpCatalogEntryOut[]> {
  return apiFetch("/api/admin/mcps/catalog", { signal });
}

// --- Admin catalog management (Postgres-backed) ---

export async function listAdminCatalog(signal?: AbortSignal): Promise<CatalogListOut> {
  return apiFetch("/api/admin/mcp-catalog", { signal });
}

export async function createCatalogEntry(
  entry: McpCatalogEntryOut,
  expectedRevision: number,
): Promise<CatalogMutationOut> {
  const query = `expected_revision=${expectedRevision}`;
  return apiFetch(`/api/admin/mcp-catalog?${query}`, {
    method: "POST",
    body: JSON.stringify(entry),
  });
}

export async function updateCatalogEntry(
  key: string,
  entry: McpCatalogEntryOut,
  expectedRevision: number,
): Promise<CatalogMutationOut> {
  const query = `expected_revision=${expectedRevision}`;
  return apiFetch(`/api/admin/mcp-catalog/${encodeURIComponent(key)}?${query}`, {
    method: "PUT",
    body: JSON.stringify(entry),
  });
}

export async function deleteCatalogEntry(key: string, expectedRevision: number): Promise<void> {
  const query = `expected_revision=${expectedRevision}`;
  return apiFetch(`/api/admin/mcp-catalog/${encodeURIComponent(key)}?${query}`, {
    method: "DELETE",
  });
}

export async function reloadCatalog(): Promise<{ revision: number }> {
  return apiFetch("/api/admin/mcp-catalog/reload", { method: "POST" });
}

// --- Staged catalog revisions (T25a lifecycle, T25b re-check) ---

export async function listCatalogRevisions(signal?: AbortSignal): Promise<CatalogRevisionListOut> {
  return apiFetch("/api/admin/mcp-catalog/revisions", { signal });
}

export async function getCatalogRevision(
  id: number,
  signal?: AbortSignal,
): Promise<CatalogRevisionDetailOut> {
  return apiFetch(`/api/admin/mcp-catalog/revisions/${id}`, { signal });
}

function revisionPromoteQuery(
  expectedRevision: number,
  expectedPromotedRevisionId: number | null,
): string {
  const params = new URLSearchParams({ expected_revision: String(expectedRevision) });
  if (expectedPromotedRevisionId !== null) {
    params.set("expected_promoted_revision_id", String(expectedPromotedRevisionId));
  }
  return params.toString();
}

export async function promoteCatalogRevision(
  id: number,
  expectedRevision: number,
  expectedPromotedRevisionId: number | null,
): Promise<CatalogPromoteOut> {
  const query = revisionPromoteQuery(expectedRevision, expectedPromotedRevisionId);
  return apiFetch(`/api/admin/mcp-catalog/revisions/${id}/promote?${query}`, { method: "POST" });
}

export async function rollbackCatalogRevision(
  expectedRevision: number,
  expectedPromotedRevisionId: number | null,
): Promise<CatalogPromoteOut> {
  const query = revisionPromoteQuery(expectedRevision, expectedPromotedRevisionId);
  return apiFetch(`/api/admin/mcp-catalog/revisions/rollback?${query}`, { method: "POST" });
}

export async function listPolicies(
  workspaceId: number,
  signal?: AbortSignal,
): Promise<PolicyOut[]> {
  return apiFetch(`/api/admin/policies?workspace_id=${workspaceId}`, { signal });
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

export async function listAgents(workspaceId: number, signal?: AbortSignal): Promise<AgentOut[]> {
  return apiFetch(`/api/admin/agents?workspace_id=${workspaceId}`, { signal });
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

/** Superadmin-only effective tool grants for one agent, grouped by MCP. */
export async function previewAgentTools(
  id: number,
  signal?: AbortSignal,
): Promise<AgentPermissionPreview[]> {
  return apiFetch(`/api/admin/agents/${id}/tools`, { signal });
}

export async function listAudit(filter: AuditFilter, signal?: AbortSignal): Promise<AuditResponse> {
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
  return apiFetch(`/api/admin/audit?${params}`, { signal });
}

export async function executeAuditQuery(query: string): Promise<AuditQueryResponse> {
  return apiFetch("/api/admin/audit/query", {
    method: "POST",
    body: JSON.stringify({ query }),
  });
}

export async function getAuditColumns(signal?: AbortSignal): Promise<AuditColumnsResponse> {
  return apiFetch("/api/admin/audit/columns", { signal });
}

export async function cacheStats(workspaceId: number, signal?: AbortSignal): Promise<CacheStats> {
  return apiFetch(`/api/admin/cache?workspace_id=${workspaceId}`, { signal });
}

export async function flushCache(workspaceId: number): Promise<{ cleared: number }> {
  return apiFetch(`/api/admin/cache?workspace_id=${workspaceId}`, { method: "DELETE" });
}

export async function listTrustedCAs(signal?: AbortSignal): Promise<TrustedCAOut[]> {
  return apiFetch("/api/admin/settings/trusted-cas", { signal });
}

export async function getTrustedCA(id: number, signal?: AbortSignal): Promise<TrustedCADetailOut> {
  return apiFetch(`/api/admin/settings/trusted-cas/${id}`, { signal });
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

export async function listUsers(signal?: AbortSignal, enabled?: boolean): Promise<UserOut[]> {
  if (enabled == null) return apiFetch("/api/admin/users", { signal });
  return apiFetch(`/api/admin/users?enabled=${enabled}`, { signal });
}

export async function getUser(id: number, signal?: AbortSignal): Promise<UserDetailOut> {
  return apiFetch(`/api/admin/users/${id}`, { signal });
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

export async function listUserWorkspaces(
  id: number,
  signal?: AbortSignal,
): Promise<UserWorkspaceMembership[]> {
  return apiFetch(`/api/admin/users/${id}/workspaces`, { signal });
}

// --- Groups ---

export async function listGroups(signal?: AbortSignal): Promise<GroupOut[]> {
  return apiFetch("/api/admin/groups", { signal });
}

export async function createGroup(body: GroupIn): Promise<GroupOut> {
  return apiFetch("/api/admin/groups", { method: "POST", body: JSON.stringify(body) });
}

export async function getGroup(id: number, signal?: AbortSignal): Promise<GroupOut> {
  return apiFetch(`/api/admin/groups/${id}`, { signal });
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

export async function listGroupMembers(
  groupId: number,
  signal?: AbortSignal,
): Promise<GroupMemberOut[]> {
  return apiFetch(`/api/admin/groups/${groupId}/members`, { signal });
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

export async function listMyWorkspaces(signal?: AbortSignal): Promise<WorkspaceOut[]> {
  return apiFetch("/api/workspaces", { signal });
}

export async function createUserWorkspace(body: WorkspaceIn): Promise<WorkspaceOut> {
  return apiFetch("/api/workspaces", { method: "POST", body: JSON.stringify(body) });
}

export async function listInvitableUsers(
  workspaceId: number,
  signal?: AbortSignal,
): Promise<InvitableUserOut[]> {
  return apiFetch(`/api/workspaces/${workspaceId}/invitable-users`, { signal });
}

export async function listInvitableGroups(
  workspaceId: number,
  signal?: AbortSignal,
): Promise<GroupOut[]> {
  return apiFetch(`/api/workspaces/${workspaceId}/invitable-groups`, { signal });
}

// --- User-facing read-only workspace resources ---

export async function listUserMcpCatalog(
  workspaceId: number,
  signal?: AbortSignal,
): Promise<McpCatalogEntryOut[]> {
  // The catalog is global; the workspace-scoped route gates access by membership.
  return apiFetch(`/api/workspaces/${workspaceId}/mcp-catalog`, { signal });
}

export async function listUserMcps(workspaceId: number, signal?: AbortSignal): Promise<McpOut[]> {
  return apiFetch(`/api/workspaces/${workspaceId}/mcps`, { signal });
}

export async function listUserAgents(
  workspaceId: number,
  signal?: AbortSignal,
): Promise<AgentOut[]> {
  return apiFetch(`/api/workspaces/${workspaceId}/agents`, { signal });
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

export async function listUserPolicies(
  workspaceId: number,
  signal?: AbortSignal,
): Promise<PolicyOut[]> {
  return apiFetch(`/api/workspaces/${workspaceId}/policies`, { signal });
}

export async function userCacheStats(
  workspaceId: number,
  signal?: AbortSignal,
): Promise<CacheStats> {
  return apiFetch(`/api/workspaces/${workspaceId}/cache/stats`, { signal });
}

export async function listUserAudit(
  filter: AuditFilter,
  signal?: AbortSignal,
): Promise<AuditResponse> {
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
  return apiFetch(`/api/workspaces/${filter.workspace_id}/audit?${params}`, { signal });
}

export async function listWorkspaceMembers(
  workspaceId: number,
  signal?: AbortSignal,
): Promise<WorkspaceMemberOut[]> {
  return apiFetch(`/api/workspaces/${workspaceId}/members`, { signal });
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

export async function listWorkspaceGroups(
  workspaceId: number,
  signal?: AbortSignal,
): Promise<GroupOut[]> {
  return apiFetch(`/api/workspaces/${workspaceId}/groups`, { signal });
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

export async function listSettings(signal?: AbortSignal): Promise<SettingOut[]> {
  return apiFetch("/api/admin/settings", { signal });
}

export async function updateSetting(key: string, body: SettingIn): Promise<SettingOut> {
  return apiFetch(`/api/admin/settings/${encodeURIComponent(key)}`, {
    method: "PUT",
    body: JSON.stringify(body),
  });
}

// --- DB-backed application config (single source of truth) ---

export async function listConfig(signal?: AbortSignal): Promise<ConfigListOut> {
  return apiFetch("/api/admin/config", { signal });
}

export async function updateConfig(body: {
  changes: Record<string, unknown>;
  /** Draft secret changes saved with the form: a string sets/replaces, null clears. */
  secrets?: Record<string, string | null>;
  expected_revision: number;
}): Promise<ConfigUpdateOut> {
  return apiFetch("/api/admin/config", {
    method: "PUT",
    body: JSON.stringify(body),
  });
}

export async function reloadConfig(): Promise<{ revision: number }> {
  return apiFetch("/api/admin/config/reload", { method: "POST" });
}

export async function listApiTokens(signal?: AbortSignal): Promise<ApiTokenOut[]> {
  return apiFetch("/api/auth/tokens", { signal });
}

export async function createApiToken(body: ApiTokenCreateIn): Promise<ApiTokenCreatedOut> {
  return apiFetch("/api/auth/tokens", { method: "POST", body: JSON.stringify(body) });
}

export async function revokeApiToken(id: number): Promise<void> {
  return apiFetch(`/api/auth/tokens/${id}`, { method: "DELETE" });
}

export async function rotateApiToken(id: number): Promise<ApiTokenCreatedOut> {
  return apiFetch(`/api/auth/tokens/${id}/rotate`, { method: "POST" });
}

// --- Skill catalog ---

function revisionQuery(expectedRevision: number): string {
  return `expected_revision=${expectedRevision}`;
}

export async function listSkillCatalog(signal?: AbortSignal): Promise<SkillCatalogListOut> {
  return apiFetch("/api/admin/skills", { signal });
}

export async function getSkillCatalogEntry(
  id: number,
  signal?: AbortSignal,
): Promise<SkillCatalogEntryOut> {
  return apiFetch(`/api/admin/skills/${id}`, { signal });
}

export async function createSkillCatalogEntry(
  body: SkillCatalogEntryIn,
  expectedRevision: number,
): Promise<SkillCatalogMutationOut> {
  return apiFetch(`/api/admin/skills?${revisionQuery(expectedRevision)}`, {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export async function updateSkillCatalogEntry(
  id: number,
  body: SkillCatalogEntryIn,
  expectedRevision: number,
): Promise<SkillCatalogMutationOut> {
  return apiFetch(`/api/admin/skills/${id}?${revisionQuery(expectedRevision)}`, {
    method: "PUT",
    body: JSON.stringify(body),
  });
}

export async function deleteSkillCatalogEntry(id: number, expectedRevision: number): Promise<void> {
  return apiFetch(`/api/admin/skills/${id}?${revisionQuery(expectedRevision)}`, {
    method: "DELETE",
  });
}

export async function rotateSkillCatalogToken(
  id: number,
  expectedRevision: number,
): Promise<SkillCatalogMutationOut> {
  return apiFetch(`/api/admin/skills/${id}/rotate-token?${revisionQuery(expectedRevision)}`, {
    method: "POST",
  });
}

export async function reloadSkillCatalog(): Promise<SkillCatalogReloadOut> {
  return apiFetch("/api/admin/skills/reload", { method: "POST" });
}

// --- Git-backed skill sources ---

export async function listSkillSources(signal?: AbortSignal): Promise<SkillSourceListOut> {
  return apiFetch("/api/admin/skills/sources", { signal });
}

export async function getSkillSource(id: number, signal?: AbortSignal): Promise<SkillSourceOut> {
  return apiFetch(`/api/admin/skills/sources/${id}`, { signal });
}

export async function createSkillSource(body: SkillSourceIn): Promise<SkillSourceOut> {
  return apiFetch("/api/admin/skills/sources", {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export async function updateSkillSource(
  id: number,
  body: SkillSourceUpdate,
): Promise<SkillSourceOut> {
  return apiFetch(`/api/admin/skills/sources/${id}`, {
    method: "PUT",
    body: JSON.stringify(body),
  });
}

export async function deleteSkillSource(id: number): Promise<void> {
  return apiFetch(`/api/admin/skills/sources/${id}`, { method: "DELETE" });
}

export async function syncSkillSource(id: number, apply?: boolean): Promise<SkillSourceSyncOut> {
  const query = apply === undefined ? "" : `?apply=${apply}`;
  return apiFetch(`/api/admin/skills/sources/${id}/sync${query}`, { method: "POST" });
}

export async function listSkillSourceRevisions(
  id: number,
  signal?: AbortSignal,
): Promise<SkillSourceRevisionsOut> {
  return apiFetch(`/api/admin/skills/sources/${id}/revisions`, { signal });
}

export async function applySkillSourceRevision(
  id: number,
  revisionId: number,
): Promise<SkillSourceSyncOut> {
  return apiFetch(`/api/admin/skills/sources/${id}/revisions/${revisionId}/apply`, {
    method: "POST",
  });
}

export async function rollbackSkillSource(
  id: number,
  revisionId: number,
): Promise<SkillSourceSyncOut> {
  return apiFetch(`/api/admin/skills/sources/${id}/rollback?revision_id=${revisionId}`, {
    method: "POST",
  });
}

export async function rotateSkillSourceCredential(
  id: number,
  credential: string,
): Promise<SkillSourceOut> {
  return apiFetch(`/api/admin/skills/sources/${id}/rotate-credential`, {
    method: "POST",
    body: JSON.stringify({ credential }),
  });
}
