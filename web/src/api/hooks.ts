import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import * as api from "./endpoints";
import { useMe } from "./me";
import { QUERY_KEYS } from "./query-keys";

export { useMe } from "./me";
export { QUERY_KEYS } from "./query-keys";

import type {
  AgentIn,
  AuditFilter,
  GroupIn,
  GroupMemberIn,
  McpCatalogEntryOut,
  McpIn,
  PolicyIn,
  SettingIn,
  SkillCatalogEntryIn,
  SkillSourceUpdate,
  UserUpdateIn,
  WorkspaceIn,
} from "./types";

export function useBootstrapStatus() {
  return useQuery({
    queryKey: QUERY_KEYS.bootstrapStatus,
    queryFn: ({ signal }) => api.bootstrapStatus(signal),
    staleTime: Infinity,
    retry: false,
  });
}

export function useSetupStatus() {
  return useQuery({
    queryKey: QUERY_KEYS.setupStatus,
    queryFn: ({ signal }) => api.setupStatus(signal),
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
    queryKey: QUERY_KEYS.oidcConfig,
    queryFn: ({ signal }) => api.oidcConfig(signal),
    staleTime: 60_000,
    retry: false,
  });
}

export function useUsers(enabled = true, accountEnabled?: boolean) {
  return useQuery({
    queryKey: accountEnabled == null ? QUERY_KEYS.users : QUERY_KEYS.usersByEnabled(accountEnabled),
    queryFn: ({ signal }) => api.listUsers(signal, accountEnabled),
    enabled,
  });
}

/** Superadmin role, plus whether /api/me has resolved (avoids a 401 flash). */
export function useAuthRole() {
  const me = useMe();
  return { isAdmin: me.data?.role === "admin", ready: me.data != null };
}

export function useHealth(refetchInterval = 30_000, enabled = true) {
  return useQuery({
    queryKey: QUERY_KEYS.health,
    queryFn: ({ signal }) => api.health(signal),
    refetchInterval,
    // Polling pauses while the tab is hidden; the interval resumes on focus.
    refetchIntervalInBackground: false,
    retry: false,
    enabled,
  });
}

/** Gateway readiness (/readyz, public probe); same visible-only polling. */
export function useReadyz(refetchInterval = 30_000) {
  return useQuery({
    queryKey: QUERY_KEYS.readyz,
    queryFn: ({ signal }) => api.readyz(signal),
    refetchInterval,
    refetchIntervalInBackground: false,
    retry: false,
  });
}

export function useWorkspaces() {
  return useQuery({
    queryKey: QUERY_KEYS.workspaces,
    queryFn: ({ signal }) => api.listWorkspaces(signal),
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
    queryFn: ({ signal }) => (isAdmin ? api.listWorkspaces(signal) : api.listMyWorkspaces(signal)),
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
    mutationFn: ({ id, body }: { id: number; body: WorkspaceIn }) => api.updateWorkspace(id, body),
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

export function useMcps(workspaceId: number, options: { refetchInterval?: number } = {}) {
  const me = useMe();
  const isAdmin = me.data?.role === "admin";
  return useQuery({
    queryKey: isAdmin ? QUERY_KEYS.adminMcps(workspaceId) : QUERY_KEYS.mcps(workspaceId),
    queryFn: ({ signal }) =>
      isAdmin ? api.listMcps(workspaceId, signal) : api.listUserMcps(workspaceId, signal),
    enabled: workspaceId > 0 && me.data != null,
    retry: false,
    refetchInterval: options.refetchInterval,
    // Keep polling tied to a visible page; hidden tabs resume on focus.
    refetchIntervalInBackground: false,
  });
}

export function useMcpCatalog(workspaceId: number | undefined) {
  const me = useMe();
  const isAdmin = me.data?.role === "admin";
  return useQuery({
    // Keep this key distinct from QUERY_KEYS.adminCatalog ("mcp/catalog/admin"),
    // which stores CatalogListOut; this query stores McpCatalogEntry[].
    queryKey: QUERY_KEYS.mcpCatalogEntries(isAdmin ? "global" : (workspaceId ?? 0)),
    queryFn: ({ signal }) =>
      isAdmin ? api.listMcpCatalog(signal) : api.listUserMcpCatalog(workspaceId ?? 0, signal),
    enabled: isAdmin || (workspaceId != null && me.data != null),
  });
}

export function useAdminCatalog() {
  return useQuery({
    queryKey: QUERY_KEYS.adminCatalog,
    queryFn: ({ signal }) => api.listAdminCatalog(signal),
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
    mutationFn: ({ key, expectedRevision }: { key: string; expectedRevision: number }) =>
      api.deleteCatalogEntry(key, expectedRevision),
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

export function useCatalogRevisions() {
  return useQuery({
    queryKey: QUERY_KEYS.catalogRevisions,
    queryFn: ({ signal }) => api.listCatalogRevisions(signal),
    retry: false,
  });
}

export function useCatalogRevision(id: number | null) {
  return useQuery({
    queryKey: QUERY_KEYS.catalogRevision(id ?? 0),
    queryFn: ({ signal }) => api.getCatalogRevision(id as number, signal),
    enabled: id != null,
    retry: false,
  });
}

export function usePromoteCatalogRevision() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({
      id,
      expectedRevision,
      expectedPromotedRevisionId,
    }: {
      id: number;
      expectedRevision: number;
      expectedPromotedRevisionId: number | null;
    }) => api.promoteCatalogRevision(id, expectedRevision, expectedPromotedRevisionId),
    onSuccess: () => {
      client.invalidateQueries({ queryKey: QUERY_KEYS.catalogRevisions });
      client.invalidateQueries({ queryKey: QUERY_KEYS.adminCatalog });
      client.invalidateQueries({ queryKey: QUERY_KEYS.mcpCatalog });
    },
  });
}

export function useRollbackCatalogRevision() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({
      expectedRevision,
      expectedPromotedRevisionId,
    }: {
      expectedRevision: number;
      expectedPromotedRevisionId: number | null;
    }) => api.rollbackCatalogRevision(expectedRevision, expectedPromotedRevisionId),
    onSuccess: () => {
      client.invalidateQueries({ queryKey: QUERY_KEYS.catalogRevisions });
      client.invalidateQueries({ queryKey: QUERY_KEYS.adminCatalog });
      client.invalidateQueries({ queryKey: QUERY_KEYS.mcpCatalog });
    },
  });
}

export function useMcpEvents(id: number | null) {
  return useQuery({
    queryKey: id == null ? QUERY_KEYS.mcpEventsNone : QUERY_KEYS.mcpEvents(id),
    queryFn: ({ signal }) => api.listMcpEvents(id as number, undefined, signal),
    enabled: id != null,
  });
}

/**
 * Bounded admin tool inventory for one MCP (infinite: "Load more" pages by
 * offset). ``tool`` is the server-side exact-name filter, so callers debounce
 * before passing it.
 */
export function useMcpTools(
  mcpId: number | null,
  filter: { tool?: string; limit?: number; enabled?: boolean } = {},
) {
  const { tool = "", limit = 50, enabled = true } = filter;
  return useInfiniteQuery({
    queryKey: QUERY_KEYS.mcpTools(mcpId ?? 0, false, tool, limit),
    queryFn: ({ pageParam, signal }) =>
      api.listMcpTools(
        mcpId as number,
        { tool: tool || undefined, limit, offset: pageParam },
        signal,
      ),
    initialPageParam: 0,
    getNextPageParam: (lastPage) => {
      const next = lastPage.offset + lastPage.returned;
      return lastPage.returned > 0 && next < lastPage.total ? next : undefined;
    },
    enabled: mcpId != null && enabled,
    retry: false,
  });
}

/** One tool's bounded input schema, fetched only when its viewer expands. */
export function useMcpToolSchema(mcpId: number | null, tool: string | null, enabled = true) {
  return useQuery({
    queryKey: QUERY_KEYS.mcpTools(mcpId ?? 0, true, tool ?? "", 1),
    queryFn: ({ signal }) =>
      api.listMcpTools(
        mcpId as number,
        { includeSchema: true, tool: tool as string, limit: 1 },
        signal,
      ),
    enabled: mcpId != null && tool != null && enabled,
    retry: false,
  });
}

export function usePolicies(workspaceId: number) {
  const me = useMe();
  const isAdmin = me.data?.role === "admin";
  return useQuery({
    queryKey: isAdmin ? QUERY_KEYS.adminPolicies(workspaceId) : QUERY_KEYS.policies(workspaceId),
    queryFn: ({ signal }) =>
      isAdmin ? api.listPolicies(workspaceId, signal) : api.listUserPolicies(workspaceId, signal),
    enabled: workspaceId > 0 && me.data != null,
    retry: false,
  });
}

export function useAgents(workspaceId: number) {
  const me = useMe();
  const isAdmin = me.data?.role === "admin";
  return useQuery({
    queryKey: isAdmin ? QUERY_KEYS.adminAgents(workspaceId) : QUERY_KEYS.agents(workspaceId),
    queryFn: ({ signal }) =>
      isAdmin ? api.listAgents(workspaceId, signal) : api.listUserAgents(workspaceId, signal),
    enabled: workspaceId > 0 && me.data != null,
    retry: false,
  });
}

export function useAudit(filter: AuditFilter, enabled = true) {
  const me = useMe();
  const isAdmin = me.data?.role === "admin";
  return useQuery({
    queryKey: isAdmin ? QUERY_KEYS.adminAudit(filter) : QUERY_KEYS.audit(filter),
    queryFn: ({ signal }) =>
      isAdmin ? api.listAudit(filter, signal) : api.listUserAudit(filter, signal),
    enabled: enabled && (isAdmin || (filter.workspace_id ?? 0) > 0),
    placeholderData: (prev) => prev,
  });
}

/** Paginated workspace audit list (user-scoped, read-only). */
export function useUserAuditInfinite(filter: AuditFilter, enabled = true) {
  return useInfiniteQuery({
    queryKey: QUERY_KEYS.auditUserInfinite(filter),
    queryFn: ({ pageParam, signal }) => api.listUserAudit({ ...filter, offset: pageParam }, signal),
    initialPageParam: 0,
    getNextPageParam: (lastPage, allPages) => {
      const loaded = allPages.reduce((sum, page) => sum + page.items.length, 0);
      return lastPage.items.length > 0 && loaded < lastPage.total ? loaded : undefined;
    },
    enabled,
  });
}

/** Paginated audit list used by the audit explorer ("Load more"). */
export function useAuditInfinite(filter: AuditFilter, enabled = true) {
  return useInfiniteQuery({
    queryKey: QUERY_KEYS.auditInfinite(filter),
    queryFn: ({ pageParam, signal }) => api.listAudit({ ...filter, offset: pageParam }, signal),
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
    queryKey: isAdmin
      ? QUERY_KEYS.adminCache(workspaceId as number)
      : QUERY_KEYS.cache(workspaceId as number),
    queryFn: ({ signal }) =>
      isAdmin
        ? api.cacheStats(workspaceId as number, signal)
        : api.userCacheStats(workspaceId as number, signal),
    enabled: workspaceId != null && workspaceId > 0 && me.data != null,
    retry: false,
  });
}

type InvalidatedResource = "mcps" | "policies" | "agents";

function useWorkspaceInvalidator(workspaceId: number | undefined, resource: InvalidatedResource) {
  const client = useQueryClient();
  return () => {
    if (workspaceId == null) return;
    if (resource === "mcps") {
      client.invalidateQueries({ queryKey: QUERY_KEYS.mcps(workspaceId) });
    } else if (resource === "policies") {
      client.invalidateQueries({ queryKey: QUERY_KEYS.policies(workspaceId) });
    } else {
      client.invalidateQueries({ queryKey: QUERY_KEYS.agents(workspaceId) });
    }
  };
}

/**
 * Shared post-mutation invalidation for workspace-scoped resources. A missing
 * workspace disables invalidation, matching the page-scoped hook contract.
 */
function useInvalidatingMutation<TData, TVariables>(
  workspaceId: number | undefined,
  resource: InvalidatedResource,
  mutationFn: (variables: TVariables) => Promise<TData>,
) {
  const invalidate = useWorkspaceInvalidator(workspaceId, resource);
  return useMutation({ mutationFn, onSuccess: invalidate });
}

export function useCreateMcp(workspaceId: number | undefined) {
  return useInvalidatingMutation(workspaceId, "mcps", api.createMcp);
}

export function useUpdateMcp(workspaceId: number | undefined) {
  return useInvalidatingMutation(workspaceId, "mcps", ({ id, body }: { id: number; body: McpIn }) =>
    api.updateMcp(id, body),
  );
}

export function useDeleteMcp(workspaceId: number | undefined) {
  return useInvalidatingMutation(workspaceId, "mcps", api.deleteMcp);
}

export function useTestMcp(workspaceId: number | undefined) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: api.testMcp,
    onSuccess: (_data, id) => {
      client.invalidateQueries({ queryKey: QUERY_KEYS.mcpEvents(id) });
      if (workspaceId != null) client.invalidateQueries({ queryKey: QUERY_KEYS.mcps(workspaceId) });
    },
  });
}

export function usePreflightMcp(workspaceId: number | undefined) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: api.preflightMcp,
    onSuccess: (_data, id) => {
      client.invalidateQueries({ queryKey: QUERY_KEYS.mcpEvents(id) });
      if (workspaceId != null) client.invalidateQueries({ queryKey: QUERY_KEYS.mcps(workspaceId) });
    },
  });
}

export function useReconnectMcp(workspaceId: number | undefined) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: api.reconnectMcp,
    onSuccess: (_data, id) => {
      if (workspaceId != null) client.invalidateQueries({ queryKey: QUERY_KEYS.mcps(workspaceId) });
      client.invalidateQueries({ queryKey: QUERY_KEYS.mcpEvents(id) });
    },
  });
}

export function usePullMcpImage(workspaceId: number | undefined) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: api.pullMcpImage,
    onSuccess: (_data, _id) => {
      if (workspaceId != null) client.invalidateQueries({ queryKey: QUERY_KEYS.mcps(workspaceId) });
    },
  });
}

export function useContainerLogs(id: number | null, tail = 200) {
  return useQuery({
    queryKey: QUERY_KEYS.mcpLogs(id, tail),
    queryFn: ({ signal }) => api.containerLogs(id as number, tail, signal),
    enabled: id != null,
  });
}

export function useCreatePolicy(workspaceId: number | undefined) {
  return useInvalidatingMutation(workspaceId, "policies", api.createPolicy);
}

export function useUpdatePolicy(workspaceId: number | undefined) {
  return useInvalidatingMutation(
    workspaceId,
    "policies",
    ({ id, body }: { id: number; body: PolicyIn }) => api.updatePolicy(id, body),
  );
}

export function useDeletePolicy(workspaceId: number | undefined) {
  return useInvalidatingMutation(workspaceId, "policies", api.deletePolicy);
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

export function useCreateAgent(workspaceId: number | undefined) {
  const agentApi = useAgentMutationApi();
  return useInvalidatingMutation(workspaceId, "agents", agentApi.create);
}

export function useUpdateAgent(workspaceId: number | undefined) {
  const agentApi = useAgentMutationApi();
  return useInvalidatingMutation(
    workspaceId,
    "agents",
    ({ id, body }: { id: number; body: AgentIn }) => agentApi.update(id, body),
  );
}

export function useDeleteAgent(workspaceId: number | undefined) {
  const agentApi = useAgentMutationApi();
  return useInvalidatingMutation(workspaceId, "agents", agentApi.remove);
}

export function useRotateAgentKey(workspaceId: number | undefined) {
  const agentApi = useAgentMutationApi();
  return useInvalidatingMutation(workspaceId, "agents", agentApi.rotate);
}

/**
 * Effective tools for one agent (superadmin preview). The admin-only route is
 * fetched lazily: the query stays idle until a dialog supplies an id.
 */
export function useAgentTools(agentId: number | null) {
  return useQuery({
    queryKey: agentId == null ? QUERY_KEYS.agentToolsNone : QUERY_KEYS.agentTools(agentId),
    queryFn: ({ signal }) => api.previewAgentTools(agentId as number, signal),
    enabled: agentId != null,
    retry: false,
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
    mutationFn: (params: { username: string; password: string; setup_token?: string }) =>
      api.bootstrap(params.username, params.password, params.setup_token),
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
    queryFn: ({ signal }) => api.listTrustedCAs(signal),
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
    queryFn: ({ signal }) => api.listSettings(signal),
  });
}

export function useUpdateSetting() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ key, body }: { key: string; body: SettingIn }) => api.updateSetting(key, body),
    onSuccess: () => {
      client.invalidateQueries({ queryKey: QUERY_KEYS.settings });
    },
  });
}

// --- DB-backed config ---

export function useConfig(options?: { enabled?: boolean }) {
  return useQuery({
    queryKey: QUERY_KEYS.config,
    queryFn: ({ signal }) => api.listConfig(signal),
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
    queryKey: id == null ? QUERY_KEYS.userNone : QUERY_KEYS.user(id),
    queryFn: ({ signal }) => api.getUser(id as number, signal),
    enabled: id != null,
  });
}

export function useUserWorkspaces(id: number | null) {
  return useQuery({
    queryKey: id == null ? QUERY_KEYS.userWorkspacesNone : QUERY_KEYS.userWorkspaces(id),
    queryFn: ({ signal }) => api.listUserWorkspaces(id as number, signal),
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
    queryFn: ({ signal }) => api.listGroups(signal),
  });
}

export function useGroup(id: number | null) {
  return useQuery({
    queryKey: id == null ? QUERY_KEYS.groupNone : QUERY_KEYS.group(id),
    queryFn: ({ signal }) => api.getGroup(id as number, signal),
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
    queryKey: groupId == null ? QUERY_KEYS.groupMembersNone : QUERY_KEYS.groupMembers(groupId),
    queryFn: ({ signal }) => api.listGroupMembers(groupId as number, signal),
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
    queryFn: ({ signal }) => api.listMyWorkspaces(signal),
  });
}

export function useInvitableUsers(workspaceId: number | null) {
  return useQuery({
    queryKey:
      workspaceId == null ? QUERY_KEYS.invitableUsersNone : QUERY_KEYS.invitableUsers(workspaceId),
    queryFn: ({ signal }) => api.listInvitableUsers(workspaceId as number, signal),
    enabled: workspaceId != null,
  });
}

export function useInvitableGroups(workspaceId: number | null) {
  return useQuery({
    queryKey:
      workspaceId == null
        ? QUERY_KEYS.invitableGroupsNone
        : QUERY_KEYS.invitableGroups(workspaceId),
    queryFn: ({ signal }) => api.listInvitableGroups(workspaceId as number, signal),
    enabled: workspaceId != null,
  });
}

export function useWorkspaceMembers(workspaceId: number | null) {
  return useQuery({
    queryKey:
      workspaceId == null
        ? QUERY_KEYS.workspaceMembersNone
        : QUERY_KEYS.workspaceMembers(workspaceId),
    queryFn: ({ signal }) => api.listWorkspaceMembers(workspaceId as number, signal),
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
    queryKey:
      workspaceId == null
        ? QUERY_KEYS.workspaceGroupsNone
        : QUERY_KEYS.workspaceGroups(workspaceId),
    queryFn: ({ signal }) => api.listWorkspaceGroups(workspaceId as number, signal),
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
      // The old owner is demoted to admin and the target becomes owner: refresh
      // the member table, both workspace lists and the cached /api/me identity.
      client.invalidateQueries({ queryKey: QUERY_KEYS.workspaceMembers(workspaceId) });
      client.invalidateQueries({ queryKey: QUERY_KEYS.workspaces });
      client.invalidateQueries({ queryKey: QUERY_KEYS.myWorkspaces });
      client.invalidateQueries({ queryKey: QUERY_KEYS.me });
    },
  });
}

export function useApiTokens(enabled = true) {
  return useQuery({
    queryKey: QUERY_KEYS.apiTokens,
    queryFn: ({ signal }) => api.listApiTokens(signal),
    enabled,
  });
}

export function useCreateApiToken() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: api.createApiToken,
    onSuccess: () => {
      client.invalidateQueries({ queryKey: QUERY_KEYS.apiTokens });
    },
  });
}

export function useRevokeApiToken() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: api.revokeApiToken,
    onSuccess: () => {
      client.invalidateQueries({ queryKey: QUERY_KEYS.apiTokens });
    },
  });
}

export function useRotateApiToken() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: api.rotateApiToken,
    onSuccess: () => {
      client.invalidateQueries({ queryKey: QUERY_KEYS.apiTokens });
    },
  });
}

// --- Skill catalog ---

interface SkillRevisionedArgs {
  expectedRevision: number;
}

interface SkillSaveArgs extends SkillRevisionedArgs {
  body: SkillCatalogEntryIn;
}

interface SkillEntryArgs extends SkillRevisionedArgs {
  id: number;
}

export function useSkillCatalog() {
  return useQuery({
    queryKey: QUERY_KEYS.skillCatalog,
    queryFn: ({ signal }) => api.listSkillCatalog(signal),
    retry: false,
  });
}

function useInvalidateSkillCatalog() {
  const client = useQueryClient();
  return () => client.invalidateQueries({ queryKey: QUERY_KEYS.skillCatalog });
}

export function useCreateSkillCatalogEntry() {
  const invalidate = useInvalidateSkillCatalog();
  return useMutation({
    mutationFn: ({ body, expectedRevision }: SkillSaveArgs) =>
      api.createSkillCatalogEntry(body, expectedRevision),
    onSuccess: invalidate,
  });
}

export function useUpdateSkillCatalogEntry() {
  const invalidate = useInvalidateSkillCatalog();
  return useMutation({
    mutationFn: ({ id, body, expectedRevision }: SkillSaveArgs & { id: number }) =>
      api.updateSkillCatalogEntry(id, body, expectedRevision),
    onSuccess: invalidate,
  });
}

export function useDeleteSkillCatalogEntry() {
  const invalidate = useInvalidateSkillCatalog();
  return useMutation({
    mutationFn: ({ id, expectedRevision }: SkillEntryArgs) =>
      api.deleteSkillCatalogEntry(id, expectedRevision),
    onSuccess: invalidate,
  });
}

export function useRotateSkillCatalogToken() {
  const invalidate = useInvalidateSkillCatalog();
  return useMutation({
    mutationFn: ({ id, expectedRevision }: SkillEntryArgs) =>
      api.rotateSkillCatalogToken(id, expectedRevision),
    onSuccess: invalidate,
  });
}

export function useReloadSkillCatalog() {
  const invalidate = useInvalidateSkillCatalog();
  return useMutation({
    mutationFn: api.reloadSkillCatalog,
    onSuccess: invalidate,
  });
}

// --- Git-backed skill sources ---

export function useSkillSources() {
  return useQuery({
    queryKey: QUERY_KEYS.skillSources,
    queryFn: ({ signal }) => api.listSkillSources(signal),
    retry: false,
  });
}

export function useSkillSource(id: number | null) {
  return useQuery({
    queryKey: id == null ? QUERY_KEYS.skillSourceNone : QUERY_KEYS.skillSource(id),
    queryFn: ({ signal }) => api.getSkillSource(id as number, signal),
    enabled: id != null,
    retry: false,
  });
}

export function useSkillSourceRevisions(id: number | null) {
  return useQuery({
    queryKey:
      id == null ? QUERY_KEYS.skillSourceRevisionsNone : QUERY_KEYS.skillSourceRevisions(id),
    queryFn: ({ signal }) => api.listSkillSourceRevisions(id as number, signal),
    enabled: id != null,
    retry: false,
  });
}

function useInvalidateSkillSources() {
  const client = useQueryClient();
  return (id?: number) => {
    void client.invalidateQueries({ queryKey: QUERY_KEYS.skillSources });
    if (id !== undefined) {
      void client.invalidateQueries({ queryKey: QUERY_KEYS.skillSource(id) });
      void client.invalidateQueries({ queryKey: QUERY_KEYS.skillSourceRevisions(id) });
    }
    void client.invalidateQueries({ queryKey: QUERY_KEYS.skillCatalog });
  };
}

export function useCreateSkillSource() {
  const invalidate = useInvalidateSkillSources();
  return useMutation({
    mutationFn: api.createSkillSource,
    onSuccess: (row) => invalidate(row.id),
  });
}

export function useUpdateSkillSource() {
  const invalidate = useInvalidateSkillSources();
  return useMutation({
    mutationFn: ({ id, body }: { id: number; body: SkillSourceUpdate }) =>
      api.updateSkillSource(id, body),
    onSuccess: (row) => invalidate(row.id),
  });
}

export function useDeleteSkillSource() {
  const invalidate = useInvalidateSkillSources();
  return useMutation({
    mutationFn: ({ id }: { id: number }) => api.deleteSkillSource(id),
    onSuccess: (_data, { id }) => invalidate(id),
  });
}

export function useSyncSkillSource() {
  const invalidate = useInvalidateSkillSources();
  return useMutation({
    mutationFn: ({ id, apply }: { id: number; apply?: boolean }) => api.syncSkillSource(id, apply),
    onSuccess: (_data, { id }) => invalidate(id),
  });
}

export function useApplySkillSourceRevision() {
  const invalidate = useInvalidateSkillSources();
  return useMutation({
    mutationFn: ({ id, revisionId }: { id: number; revisionId: number }) =>
      api.applySkillSourceRevision(id, revisionId),
    onSuccess: (_data, { id }) => invalidate(id),
  });
}

export function useRollbackSkillSource() {
  const invalidate = useInvalidateSkillSources();
  return useMutation({
    mutationFn: ({ id, revisionId }: { id: number; revisionId: number }) =>
      api.rollbackSkillSource(id, revisionId),
    onSuccess: (_data, { id }) => invalidate(id),
  });
}

export function useRotateSkillSourceCredential() {
  const invalidate = useInvalidateSkillSources();
  return useMutation({
    mutationFn: ({ id, credential }: { id: number; credential: string }) =>
      api.rotateSkillSourceCredential(id, credential),
    onSuccess: (row) => invalidate(row.id),
  });
}
