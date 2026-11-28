import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useWorkspace } from "../contexts/workspace-context";
import * as api from "./endpoints";
import type {
  AgentIn,
  AuditFilter,
  GroupIn,
  GroupMemberIn,
  McpCatalogEntryOut,
  McpIn,
  PolicyIn,
  SettingIn,
  UserUpdateIn,
  WorkspaceIn,
} from "./types";

export const QUERY_KEYS = {
  bootstrapStatus: ["bootstrap", "status"] as const,
  setupStatus: ["setup", "status"] as const,
  me: ["me"] as const,
  health: ["health"] as const,
  workspaces: ["workspaces"] as const,
  mcps: (workspaceId: number) => ["mcps", workspaceId] as const,
  mcpEvents: (id: number) => ["mcps", id, "events"] as const,
  mcpCatalog: ["mcp", "catalog"] as const,
  adminCatalog: ["mcp", "catalog", "admin"] as const,
  policies: (workspaceId: number) => ["policies", workspaceId] as const,
  agents: (workspaceId: number) => ["agents", workspaceId] as const,
  audit: (filter: AuditFilter) => ["audit", filter] as const,
  cache: (workspaceId: number) => ["cache", "stats", workspaceId] as const,
  trustedCAs: ["trusted-cas"] as const,
  users: ["users"] as const,
  user: (id: number) => ["users", id] as const,
  groups: ["groups"] as const,
  group: (id: number) => ["groups", id] as const,
  groupMembers: (id: number) => ["groups", id, "members"] as const,
  myWorkspaces: ["workspaces", "me"] as const,
  workspaceMembers: (id: number) => ["workspaces", id, "members"] as const,
  workspaceGroups: (id: number) => ["workspaces", id, "groups"] as const,
  invitableUsers: (id: number) => ["workspaces", id, "invitable-users"] as const,
  invitableGroups: (id: number) => ["workspaces", id, "invitable-groups"] as const,
  settings: ["settings"] as const,
  config: ["config"] as const,
};

export function useBootstrapStatus() {
  return useQuery({
    queryKey: QUERY_KEYS.bootstrapStatus,
    queryFn: api.bootstrapStatus,
    staleTime: Infinity,
    retry: false,
  });
}

export function useSetupStatus() {
  return useQuery({
    queryKey: QUERY_KEYS.setupStatus,
    queryFn: api.setupStatus,
    retry: false,
  });
}

export function useCompleteSetup() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: api.completeSetup,
    onSuccess: () => {
      client.invalidateQueries({ queryKey: QUERY_KEYS.setupStatus });
      client.invalidateQueries({ queryKey: QUERY_KEYS.bootstrapStatus });
      client.invalidateQueries({ queryKey: QUERY_KEYS.config });
    },
  });
}

export function useOIDCConfig() {
  return useQuery({
    queryKey: ["oidc-config"] as const,
    queryFn: api.oidcConfig,
    staleTime: 60_000,
    retry: false,
  });
}

export function useUsers(enabled = true) {
  return useQuery({
    queryKey: QUERY_KEYS.users,
    queryFn: api.listUsers,
    enabled,
  });
}

export function useMe() {
  return useQuery({
    queryKey: QUERY_KEYS.me,
    queryFn: api.me,
    retry: (count) => count < 2,
    staleTime: 30_000,
  });
}

/** Superadmin role, plus whether /api/me has resolved (avoids a 401 flash). */
export function useAuthRole() {
  const me = useMe();
  return { isAdmin: me.data?.role === "admin", ready: me.data != null };
}

export function useHealth(refetchInterval = 30_000) {
  return useQuery({
    queryKey: QUERY_KEYS.health,
    queryFn: api.health,
    refetchInterval,
    retry: false,
  });
}

export function useWorkspaces() {
  return useQuery({
    queryKey: QUERY_KEYS.workspaces,
    queryFn: api.listWorkspaces,
  });
}

/** Workspace role of the current user; superadmins are treated as owners. */
export function useWorkspaceRole(workspaceId: number | undefined) {
  const me = useMe();
  const isAdmin = me.data?.role === "admin";
  const role = me.data?.workspaces?.find((w) => w.workspace_id === workspaceId)?.role ?? null;
  const rank = role === "owner" ? 2 : role === "admin" ? 1 : role === "member" ? 0 : -1;
  return {
    isAdmin,
    role,
    canManage: isAdmin || rank >= 1,
    ready: me.data != null,
  };
}

/** Workspaces visible to the current user (all for admins, memberships for users). */
export function useWorkspacesForCurrentUser() {
  const me = useMe();
  const isAdmin = me.data?.role === "admin";
  return useQuery({
    queryKey: isAdmin ? QUERY_KEYS.workspaces : QUERY_KEYS.myWorkspaces,
    queryFn: isAdmin ? api.listWorkspaces : api.listMyWorkspaces,
    enabled: me.data != null,
  });
}

export function useCreateWorkspace() {
  const client = useQueryClient();
  const me = useMe();
  const isAdmin = me.data?.role === "admin";
  return useMutation({
    mutationFn: (body: WorkspaceIn) =>
      isAdmin ? api.createWorkspace(body) : api.createUserWorkspace(body),
    onSuccess: () => {
      client.invalidateQueries({ queryKey: QUERY_KEYS.workspaces });
      client.invalidateQueries({ queryKey: QUERY_KEYS.myWorkspaces });
      client.invalidateQueries({ queryKey: QUERY_KEYS.me });
    },
  });
}

export function useUpdateWorkspace() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ id, body }: { id: number; body: WorkspaceIn }) =>
      api.updateWorkspace(id, body),
    onSuccess: () => {
      client.invalidateQueries({ queryKey: QUERY_KEYS.workspaces });
    },
  });
}

export function useDeleteWorkspace() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: api.deleteWorkspace,
    onSuccess: () => {
      client.invalidateQueries({ queryKey: QUERY_KEYS.workspaces });
    },
  });
}

export function useMcps(workspaceId: number) {
  const me = useMe();
  const isAdmin = me.data?.role === "admin";
  return useQuery({
    queryKey: [...QUERY_KEYS.mcps(workspaceId), isAdmin ? "admin" : "user"] as const,
    queryFn: () => (isAdmin ? api.listMcps(workspaceId) : api.listUserMcps(workspaceId)),
    enabled: workspaceId > 0 && me.data != null,
    retry: false,
  });
}

export function useMcpCatalog() {
  const { workspace } = useWorkspace();
  const me = useMe();
  const isAdmin = me.data?.role === "admin";
  return useQuery({
    // Keep this key distinct from QUERY_KEYS.adminCatalog ("mcp/catalog/admin"),
    // which stores CatalogListOut; this query stores McpCatalogEntry[].
    queryKey: [...QUERY_KEYS.mcpCatalog, "entries", isAdmin ? "global" : workspace?.id ?? 0] as const,
    queryFn: () =>
      isAdmin ? api.listMcpCatalog() : api.listUserMcpCatalog(workspace?.id ?? 0),
    enabled: isAdmin || (workspace != null && me.data != null),
  });
}

export function useAdminCatalog() {
  return useQuery({
    queryKey: QUERY_KEYS.adminCatalog,
    queryFn: api.listAdminCatalog,
    retry: false,
  });
}

export function useCreateCatalogEntry() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({
      entry,
      expectedRevision,
    }: {
      entry: McpCatalogEntryOut;
      expectedRevision: number;
    }) => api.createCatalogEntry(entry, expectedRevision),
    onSuccess: () => {
      client.invalidateQueries({ queryKey: QUERY_KEYS.adminCatalog });
      client.invalidateQueries({ queryKey: QUERY_KEYS.mcpCatalog });
    },
  });
}

export function useUpdateCatalogEntry() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({
      key,
      entry,
      expectedRevision,
    }: {
      key: string;
      entry: McpCatalogEntryOut;
      expectedRevision: number;
    }) => api.updateCatalogEntry(key, entry, expectedRevision),
    onSuccess: () => {
      client.invalidateQueries({ queryKey: QUERY_KEYS.adminCatalog });
      client.invalidateQueries({ queryKey: QUERY_KEYS.mcpCatalog });
    },
  });
}

export function useDeleteCatalogEntry() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({
      key,
      expectedRevision,
    }: {
      key: string;
      expectedRevision: number;
    }) => api.deleteCatalogEntry(key, expectedRevision),
    onSuccess: () => {
      client.invalidateQueries({ queryKey: QUERY_KEYS.adminCatalog });
      client.invalidateQueries({ queryKey: QUERY_KEYS.mcpCatalog });
    },
  });
}

export function useReloadCatalog() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: api.reloadCatalog,
    onSuccess: () => {
      client.invalidateQueries({ queryKey: QUERY_KEYS.adminCatalog });
      client.invalidateQueries({ queryKey: QUERY_KEYS.mcpCatalog });
    },
  });
}

export function useMcpEvents(id: number | null) {
  return useQuery({
    queryKey: id == null ? ["mcps", "events", "none"] : QUERY_KEYS.mcpEvents(id),
    queryFn: () => api.listMcpEvents(id as number),
    enabled: id != null,
  });
}

export function usePolicies(workspaceId: number) {
  const me = useMe();
  const isAdmin = me.data?.role === "admin";
  return useQuery({
    queryKey: [...QUERY_KEYS.policies(workspaceId), isAdmin ? "admin" : "user"] as const,
    queryFn: () => (isAdmin ? api.listPolicies(workspaceId) : api.listUserPolicies(workspaceId)),
    enabled: workspaceId > 0 && me.data != null,
    retry: false,
  });
}

export function useAgents(workspaceId: number) {
  const me = useMe();
  const isAdmin = me.data?.role === "admin";
  return useQuery({
    queryKey: [...QUERY_KEYS.agents(workspaceId), isAdmin ? "admin" : "user"] as const,
    queryFn: () => (isAdmin ? api.listAgents(workspaceId) : api.listUserAgents(workspaceId)),
    enabled: workspaceId > 0 && me.data != null,
    retry: false,
  });
}

export function useAudit(filter: AuditFilter, enabled = true) {
  const me = useMe();
  const isAdmin = me.data?.role === "admin";
  return useQuery({
    queryKey: [...QUERY_KEYS.audit(filter), isAdmin ? "admin" : "user"] as const,
    queryFn: () => (isAdmin ? api.listAudit(filter) : api.listUserAudit(filter)),
    enabled: enabled && (isAdmin || (filter.workspace_id ?? 0) > 0),
    placeholderData: (prev) => prev,
  });
}

/** Filtered audit rows for a single workspace (user-scoped, read-only). */
export function useUserAudit(filter: AuditFilter, enabled = true) {
  return useQuery({
    queryKey: ["audit", "user", filter] as const,
    queryFn: () => api.listUserAudit(filter),
    enabled: enabled && (filter.workspace_id ?? 0) > 0,
    placeholderData: (prev) => prev,
  });
}

/** Paginated audit list used by the audit explorer ("Load more"). */
export function useAuditInfinite(filter: AuditFilter, enabled = true) {
  return useInfiniteQuery({
    queryKey: ["audit", "infinite", filter] as const,
    queryFn: ({ pageParam }) => api.listAudit({ ...filter, offset: pageParam }),
    initialPageParam: 0,
    getNextPageParam: (lastPage, allPages) => {
      const loaded = allPages.reduce((sum, page) => sum + page.items.length, 0);
      return lastPage.items.length > 0 && loaded < lastPage.total ? loaded : undefined;
    },
    placeholderData: (prev) => prev,
    enabled,
  });
}

export function useAuditQuery() {
  return useMutation({
    mutationFn: (query: string) => api.executeAuditQuery(query),
  });
}

export function useCacheStats(workspaceId: number | undefined) {
  const me = useMe();
  const isAdmin = me.data?.role === "admin";
  return useQuery({
    queryKey: [...QUERY_KEYS.cache(workspaceId as number), isAdmin ? "admin" : "user"] as const,
    queryFn: () =>
      isAdmin
        ? api.cacheStats(workspaceId as number)
        : api.userCacheStats(workspaceId as number),
    enabled: workspaceId != null && workspaceId > 0 && me.data != null,
    retry: false,
  });
}

export function useCreateMcp() {
  const client = useQueryClient();
  const { workspace } = useWorkspace();
  return useMutation({
    mutationFn: api.createMcp,
    onSuccess: () => {
      if (workspace) client.invalidateQueries({ queryKey: QUERY_KEYS.mcps(workspace.id) });
    },
  });
}

export function useUpdateMcp() {
  const client = useQueryClient();
  const { workspace } = useWorkspace();
  return useMutation({
    mutationFn: ({ id, body }: { id: number; body: McpIn }) => api.updateMcp(id, body),
    onSuccess: () => {
      if (workspace) client.invalidateQueries({ queryKey: QUERY_KEYS.mcps(workspace.id) });
    },
  });
}

export function useDeleteMcp() {
  const client = useQueryClient();
  const { workspace } = useWorkspace();
  return useMutation({
    mutationFn: api.deleteMcp,
    onSuccess: () => {
      if (workspace) client.invalidateQueries({ queryKey: QUERY_KEYS.mcps(workspace.id) });
    },
  });
}

export function useTestMcp() {
  const client = useQueryClient();
  const { workspace } = useWorkspace();
  return useMutation({
    mutationFn: api.testMcp,
    onSuccess: (_data, id) => {
      client.invalidateQueries({ queryKey: QUERY_KEYS.mcpEvents(id) });
      if (workspace) client.invalidateQueries({ queryKey: QUERY_KEYS.mcps(workspace.id) });
    },
  });
}

export function usePreflightMcp() {
  const client = useQueryClient();
  const { workspace } = useWorkspace();
  return useMutation({
    mutationFn: api.preflightMcp,
    onSuccess: (_data, id) => {
      client.invalidateQueries({ queryKey: QUERY_KEYS.mcpEvents(id) });
      if (workspace) client.invalidateQueries({ queryKey: QUERY_KEYS.mcps(workspace.id) });
    },
  });
}

export function useReconnectMcp() {
  const client = useQueryClient();
  const { workspace } = useWorkspace();
  return useMutation({
    mutationFn: api.reconnectMcp,
    onSuccess: (_data, id) => {
      if (workspace) client.invalidateQueries({ queryKey: QUERY_KEYS.mcps(workspace.id) });
      client.invalidateQueries({ queryKey: QUERY_KEYS.mcpEvents(id) });
    },
  });
}

export function usePullMcpImage() {
  const client = useQueryClient();
  const { workspace } = useWorkspace();
  return useMutation({
    mutationFn: api.pullMcpImage,
    onSuccess: (_data, _id) => {
      if (workspace) client.invalidateQueries({ queryKey: QUERY_KEYS.mcps(workspace.id) });
    },
  });
}

export function useContainerLogs(id: number | null) {
  return useQuery({
    queryKey: ["mcps", id, "logs"] as const,
    queryFn: () => api.containerLogs(id as number),
    enabled: id != null,
  });
}

export function useCreatePolicy() {
  const client = useQueryClient();
  const { workspace } = useWorkspace();
  return useMutation({
    mutationFn: api.createPolicy,
    onSuccess: () => {
      if (workspace) client.invalidateQueries({ queryKey: QUERY_KEYS.policies(workspace.id) });
    },
  });
}

export function useUpdatePolicy() {
  const client = useQueryClient();
  const { workspace } = useWorkspace();
  return useMutation({
    mutationFn: ({ id, body }: { id: number; body: PolicyIn }) => api.updatePolicy(id, body),
    onSuccess: () => {
      if (workspace) client.invalidateQueries({ queryKey: QUERY_KEYS.policies(workspace.id) });
    },
  });
}

export function useDeletePolicy() {
  const client = useQueryClient();
  const { workspace } = useWorkspace();
  return useMutation({
    mutationFn: api.deletePolicy,
    onSuccess: () => {
      if (workspace) client.invalidateQueries({ queryKey: QUERY_KEYS.policies(workspace.id) });
    },
  });
}

/** Superadmins use /api/admin; OIDC users self-service via /api/user. */
export function useAgentMutationApi() {
  const { isAdmin } = useAuthRole();
  return {
    create: isAdmin ? api.createAgent : api.createUserAgent,
    update: isAdmin ? api.updateAgent : api.updateUserAgent,
    remove: isAdmin ? api.deleteAgent : api.deleteUserAgent,
    rotate: isAdmin ? api.rotateAgentKey : api.rotateUserAgentKey,
  };
}

export function useCreateAgent() {
  const client = useQueryClient();
  const { workspace } = useWorkspace();
  const agentApi = useAgentMutationApi();
  return useMutation({
    mutationFn: agentApi.create,
    onSuccess: () => {
      if (workspace) client.invalidateQueries({ queryKey: QUERY_KEYS.agents(workspace.id) });
    },
  });
}

export function useUpdateAgent() {
  const client = useQueryClient();
  const { workspace } = useWorkspace();
  const agentApi = useAgentMutationApi();
  return useMutation({
    mutationFn: ({ id, body }: { id: number; body: AgentIn }) => agentApi.update(id, body),
    onSuccess: () => {
      if (workspace) client.invalidateQueries({ queryKey: QUERY_KEYS.agents(workspace.id) });
    },
  });
}

export function useDeleteAgent() {
  const client = useQueryClient();
  const { workspace } = useWorkspace();
  const agentApi = useAgentMutationApi();
  return useMutation({
    mutationFn: agentApi.remove,
    onSuccess: () => {
      if (workspace) client.invalidateQueries({ queryKey: QUERY_KEYS.agents(workspace.id) });
    },
  });
}

export function useRotateAgentKey() {
  const client = useQueryClient();
  const { workspace } = useWorkspace();
  const agentApi = useAgentMutationApi();
  return useMutation({
    mutationFn: agentApi.rotate,
    onSuccess: () => {
      if (workspace) client.invalidateQueries({ queryKey: QUERY_KEYS.agents(workspace.id) });
    },
  });
}

export function useFlushCache(workspaceId: number | undefined) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: () => api.flushCache(workspaceId as number),
    onSuccess: () => {
      client.invalidateQueries({ queryKey: QUERY_KEYS.cache(workspaceId as number) });
    },
  });
}

export function useLogout() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: api.logout,
    onSuccess: () => {
      // Never leave another user's data in the cache after sign-out.
      client.clear();
    },
  });
}

export function useLogin() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (params: { login: string; password: string }) =>
      api.login(params.login, params.password),
    // RootGate mounts useMe() on signed-out pages too, so a cached 401 would
    // otherwise keep ProtectedLayout signed out for the whole staleTime window.
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: QUERY_KEYS.me });
    },
  });
}

export function useBootstrap() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (params: { username: string; password: string }) =>
      api.bootstrap(params.username, params.password),
    onSuccess: async () => {
      await Promise.all([
        client.invalidateQueries({ queryKey: QUERY_KEYS.bootstrapStatus }),
        client.invalidateQueries({ queryKey: QUERY_KEYS.me }),
      ]);
    },
  });
}

export function useTrustedCAs() {
  return useQuery({
    queryKey: QUERY_KEYS.trustedCAs,
    queryFn: api.listTrustedCAs,
  });
}

export function useCreateTrustedCA() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: api.createTrustedCA,
    onSuccess: () => {
      client.invalidateQueries({ queryKey: QUERY_KEYS.trustedCAs });
    },
  });
}

export function useDeleteTrustedCA() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: api.deleteTrustedCA,
    onSuccess: () => {
      client.invalidateQueries({ queryKey: QUERY_KEYS.trustedCAs });
    },
  });
}

export function useSettings() {
  return useQuery({
    queryKey: QUERY_KEYS.settings,
    queryFn: api.listSettings,
  });
}

export function useUpdateSetting() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ key, body }: { key: string; body: SettingIn }) =>
      api.updateSetting(key, body),
    onSuccess: () => {
      client.invalidateQueries({ queryKey: QUERY_KEYS.settings });
    },
  });
}

// --- DB-backed config ---

export function useConfig(options?: { enabled?: boolean }) {
  return useQuery({
    queryKey: QUERY_KEYS.config,
    queryFn: api.listConfig,
    enabled: options?.enabled ?? true,
  });
}

export function useUpdateConfig() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: api.updateConfig,
    onSuccess: () => {
      client.invalidateQueries({ queryKey: QUERY_KEYS.config });
      client.invalidateQueries({ queryKey: QUERY_KEYS.bootstrapStatus });
    },
  });
}

export function useSetConfigSecret() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({
      key,
      value,
      expectedRevision,
    }: {
      key: string;
      value: string;
      expectedRevision: number;
    }) => api.setConfigSecret(key, value, expectedRevision),
    onSuccess: () => {
      client.invalidateQueries({ queryKey: QUERY_KEYS.config });
    },
  });
}

export function useClearConfigSecret() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({
      key,
      expectedRevision,
    }: {
      key: string;
      expectedRevision: number;
    }) => api.clearConfigSecret(key, expectedRevision),
    onSuccess: () => {
      client.invalidateQueries({ queryKey: QUERY_KEYS.config });
    },
  });
}

export function useReloadConfig() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: api.reloadConfig,
    onSuccess: () => {
      client.invalidateQueries({ queryKey: QUERY_KEYS.config });
    },
  });
}


// --- User management ---

export function useUser(id: number | null) {
  return useQuery({
    queryKey: id == null ? ["users", "none"] : QUERY_KEYS.user(id),
    queryFn: () => api.getUser(id as number),
    enabled: id != null,
  });
}

export function useUserWorkspaces(id: number | null) {
  return useQuery({
    queryKey: id == null ? ["users", "none", "workspaces"] : ["users", id, "workspaces"],
    queryFn: () => api.listUserWorkspaces(id as number),
    enabled: id != null,
  });
}

export function useUpdateUser() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ id, body }: { id: number; body: UserUpdateIn }) => api.updateUser(id, body),
    onSuccess: (_data, { id }) => {
      client.invalidateQueries({ queryKey: QUERY_KEYS.users });
      client.invalidateQueries({ queryKey: QUERY_KEYS.user(id) });
    },
  });
}

export function useDeleteUser() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: api.deleteUser,
    onSuccess: () => {
      client.invalidateQueries({ queryKey: QUERY_KEYS.users });
    },
  });
}


// --- Groups ---

export function useGroups() {
  return useQuery({
    queryKey: QUERY_KEYS.groups,
    queryFn: api.listGroups,
  });
}

export function useGroup(id: number | null) {
  return useQuery({
    queryKey: id == null ? ["groups", "none"] : QUERY_KEYS.group(id),
    queryFn: () => api.getGroup(id as number),
    enabled: id != null,
  });
}

export function useCreateGroup() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: api.createGroup,
    onSuccess: () => {
      client.invalidateQueries({ queryKey: QUERY_KEYS.groups });
    },
  });
}

export function useUpdateGroup() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ id, body }: { id: number; body: GroupIn }) => api.updateGroup(id, body),
    onSuccess: () => {
      client.invalidateQueries({ queryKey: QUERY_KEYS.groups });
    },
  });
}

export function useDeleteGroup() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: api.deleteGroup,
    onSuccess: () => {
      client.invalidateQueries({ queryKey: QUERY_KEYS.groups });
    },
  });
}

export function useGroupMembers(groupId: number | null) {
  return useQuery({
    queryKey: groupId == null ? ["groups", "none", "members"] : QUERY_KEYS.groupMembers(groupId),
    queryFn: () => api.listGroupMembers(groupId as number),
    enabled: groupId != null,
  });
}

export function useAddGroupMember() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ groupId, body }: { groupId: number; body: GroupMemberIn }) =>
      api.addGroupMember(groupId, body),
    onSuccess: (_data, { groupId }) => {
      client.invalidateQueries({ queryKey: QUERY_KEYS.groupMembers(groupId) });
    },
  });
}

export function useUpdateGroupMember() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({
      groupId,
      userId,
      body,
    }: {
      groupId: number;
      userId: number;
      body: { role: "owner" | "member" };
    }) => api.updateGroupMember(groupId, userId, body),
    onSuccess: (_data, { groupId }) => {
      client.invalidateQueries({ queryKey: QUERY_KEYS.groupMembers(groupId) });
    },
  });
}

export function useRemoveGroupMember() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ groupId, userId }: { groupId: number; userId: number }) =>
      api.removeGroupMember(groupId, userId),
    onSuccess: (_data, { groupId }) => {
      client.invalidateQueries({ queryKey: QUERY_KEYS.groupMembers(groupId) });
    },
  });
}


// --- User-facing workspace membership ---

export function useMyWorkspaces() {
  return useQuery({
    queryKey: QUERY_KEYS.myWorkspaces,
    queryFn: api.listMyWorkspaces,
  });
}

export function useInvitableUsers(workspaceId: number | null) {
  return useQuery({
    queryKey: workspaceId == null ? ["workspaces", "none", "invitable-users"] : QUERY_KEYS.invitableUsers(workspaceId),
    queryFn: () => api.listInvitableUsers(workspaceId as number),
    enabled: workspaceId != null,
  });
}

export function useInvitableGroups(workspaceId: number | null) {
  return useQuery({
    queryKey: workspaceId == null ? ["workspaces", "none", "invitable-groups"] : QUERY_KEYS.invitableGroups(workspaceId),
    queryFn: () => api.listInvitableGroups(workspaceId as number),
    enabled: workspaceId != null,
  });
}

export function useWorkspaceMembers(workspaceId: number | null) {
  return useQuery({
    queryKey: workspaceId == null ? ["workspaces", "none", "members"] : QUERY_KEYS.workspaceMembers(workspaceId),
    queryFn: () => api.listWorkspaceMembers(workspaceId as number),
    enabled: workspaceId != null,
  });
}

export function useAddWorkspaceMember() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({
      workspaceId,
      body,
    }: {
      workspaceId: number;
      body: { user_id: number; role: "owner" | "admin" | "member" };
    }) => api.addWorkspaceMember(workspaceId, body),
    onSuccess: (_data, { workspaceId }) => {
      client.invalidateQueries({ queryKey: QUERY_KEYS.workspaceMembers(workspaceId) });
    },
  });
}

export function useUpdateWorkspaceMemberRole() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({
      workspaceId,
      userId,
      body,
    }: {
      workspaceId: number;
      userId: number;
      body: { role: "owner" | "admin" | "member" };
    }) => api.updateWorkspaceMemberRole(workspaceId, userId, body),
    onSuccess: (_data, { workspaceId }) => {
      client.invalidateQueries({ queryKey: QUERY_KEYS.workspaceMembers(workspaceId) });
    },
  });
}

export function useRemoveWorkspaceMember() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ workspaceId, userId }: { workspaceId: number; userId: number }) =>
      api.removeWorkspaceMember(workspaceId, userId),
    onSuccess: (_data, { workspaceId }) => {
      client.invalidateQueries({ queryKey: QUERY_KEYS.workspaceMembers(workspaceId) });
    },
  });
}

export function useWorkspaceGroups(workspaceId: number | null) {
  return useQuery({
    queryKey: workspaceId == null ? ["workspaces", "none", "groups"] : QUERY_KEYS.workspaceGroups(workspaceId),
    queryFn: () => api.listWorkspaceGroups(workspaceId as number),
    enabled: workspaceId != null,
  });
}

export function useShareWorkspaceGroup() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({
      workspaceId,
      body,
    }: {
      workspaceId: number;
      body: { group_id: number; role?: "owner" | "admin" | "member" };
    }) => api.shareWorkspaceGroup(workspaceId, body),
    onSuccess: (_data, { workspaceId }) => {
      client.invalidateQueries({ queryKey: QUERY_KEYS.workspaceGroups(workspaceId) });
      client.invalidateQueries({ queryKey: QUERY_KEYS.workspaceMembers(workspaceId) });
    },
  });
}

export function useUnshareWorkspaceGroup() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ workspaceId, groupId }: { workspaceId: number; groupId: number }) =>
      api.unshareWorkspaceGroup(workspaceId, groupId),
    onSuccess: (_data, { workspaceId }) => {
      client.invalidateQueries({ queryKey: QUERY_KEYS.workspaceGroups(workspaceId) });
      client.invalidateQueries({ queryKey: QUERY_KEYS.workspaceMembers(workspaceId) });
    },
  });
}

export function useTransferOwnership() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ workspaceId, newOwnerId }: { workspaceId: number; newOwnerId: number }) =>
      api.transferWorkspaceOwnership(workspaceId, newOwnerId),
    onSuccess: (_data, { workspaceId }) => {
      client.invalidateQueries({ queryKey: QUERY_KEYS.workspaceMembers(workspaceId) });
    },
  });
}
