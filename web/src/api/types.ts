export interface AdminUserOut {
  id: number;
  username: string;
  created_at: string;
}

export interface SessionUserOut {
  id: number;
  username: string;
  role: "admin" | "user";
  display_name?: string | null;
  email?: string | null;
  created_at: string;
  workspaces?: UserWorkspaceMembership[];
}

export interface BootstrapStatusOut {
  needs_bootstrap: boolean;
  setup_completed: boolean;
  token_required: boolean;
}

export interface SetupStatusOut {
  needs_admin: boolean;
  setup_completed: boolean;
}

export interface CompleteSetupIn {
  expected_revision: number;
}

export interface CompleteSetupOut {
  revision: number;
}

export interface WorkspaceIn {
  name: string;
  description?: string | null;
}

export interface WorkspaceOut {
  id: number;
  name: string;
  slug: string;
  description: string | null;
  created_at: string;
  updated_at: string;
}

export interface WorkspaceMemberOut {
  workspace_id: number;
  user_id: number;
  username: string;
  display_name: string | null;
  email: string | null;
  role: "owner" | "admin" | "member";
  joined_at: string;
  /** Non-null when this membership is materialised by a shared group. */
  source_group_id?: number | null;
  source_group_name?: string | null;
}

export interface InvitableUserOut {
  id: number;
  username: string;
  display_name?: string | null;
  email?: string | null;
}

export interface ContainerMount {
  host: string;
  container: string;
  ro?: boolean;
}

export interface ContainerVolume {
  name: string;
  container: string;
}

export interface HttpTarget {
  container_port: number;
  path?: string;
  publish?: boolean;
  headers?: Record<string, string>;
}

export interface ContainerConfig {
  image: string;
  tag?: string;
  command?: string[];
  env?: Record<string, string>;
  network?: string;
  mounts?: ContainerMount[];
  volumes?: ContainerVolume[];
  user?: string | null;
  pull_policy?: "missing" | "always" | "never";
  http?: HttpTarget | null;
}

export interface McpOut {
  id: number;
  name: string;
  description: string | null;
  transport: string;
  container: ContainerConfig;
  container_port?: number | null;
  endpoint?: string | null;
  /** Secrets that currently hold a value; their values are absent from container.env. */
  redacted_env?: string[];
  container_status?: string | null;
  catalog_key: string | null;
  enabled: boolean;
  status: string | null;
  error: string | null;
  phase?: string | null;
  diagnostic?: McpDiagnosticOut | null;
  next_retry_at?: number | null;
  last_attempt_at?: number | null;
  tool_count: number | null;
  tools: string[] | null;
  last_seen: number | null;
  created_at: string;
  updated_at: string;
  workspace_id: number;
  workspace_name?: string | null;
  persistent?: boolean;
  data_path?: string | null;
}

export interface EnvVarSpec {
  name: string;
  description: string;
  required: boolean;
  default?: string | null;
  /** True when the value is a credential: masked, never echoed back by the API. */
  secret?: boolean;
}

export interface McpIn {
  name: string;
  description?: string | null;
  catalog_key: string;
  workspace_id: number;
  enabled: boolean;
  env?: Record<string, string> | null;
  /** Secrets to drop on update. Omitted secrets keep their stored value. */
  clear_secrets?: string[];
}

export interface McpDiagnosticOut {
  code: string;
  message: string;
  phase: string;
  status: string;
  executable?: string | null;
  container?: Record<string, unknown> | null;
}

export interface McpPreflightResult {
  ok: boolean;
  diagnostic: McpDiagnosticOut;
  executable_path?: string | null;
  started_at: number;
  finished_at: number;
}

export interface McpTestResult {
  ok: boolean;
  tools: string[];
  diagnostic: McpDiagnosticOut;
}

export interface McpReconnectResult {
  id: number;
  status: string;
}

export interface PullImageResult {
  id: number;
  image: string;
  status: string;
}

export interface ContainerLogsResult {
  logs: string;
}

export interface McpCatalogEntryOut {
  key: string;
  name: string;
  description: string;
  image: string;
  command: string[];
  persistent: boolean;
  data_path: string | null;
  env: EnvVarSpec[];
  tool_annotations: Record<string, Record<string, boolean>>;
  transport: string;
  container_port: number | null;
  path: string;
  publish: boolean;
  network: string | null;
  disable_network: boolean;
  headers: Record<string, string>;
}

export interface AdminCatalogEntryOut extends McpCatalogEntryOut {
  source: "builtin" | "custom";
  seed_hash: string | null;
  drifted: boolean;
  revision: number;
  updated_at: string | null;
  updated_by: string | null;
}

export interface CatalogListOut {
  revision: number;
  entries: AdminCatalogEntryOut[];
}

export interface CatalogMutationOut {
  revision: number;
  key: string;
}

export interface McpConnectionEventOut {
  id: number;
  mcp_id: number;
  ts: string;
  operation: string;
  status: string;
  phase: string;
  /** Backend `McpConnectionEventOut` returns these as `code` / `message`. */
  code: string;
  message: string;
  duration_ms?: number | null;
  command_executable?: string | null;
  tool_count?: number | null;
  retry_at?: string | null;
}

export interface PolicyPermissionIn {
  mcp_id: number;
  tool_name?: string | null;
  requires_hitl?: boolean;
}

export interface PolicyIn {
  name: string;
  description?: string | null;
  permissions: PolicyPermissionIn[];
  workspace_id: number;
  allowed_ips?: AllowedIPIn[];
  hitl_webhook_url?: string | null;
  agent_ids?: number[];
}

export interface PolicyPermissionOut {
  id: number;
  mcp_id: number;
  mcp_name: string | null;
  tool_name: string | null;
  requires_hitl: boolean;
}

export interface PolicyAgentOut {
  id: number;
  name: string;
  enabled: boolean;
}

export interface PolicyOut {
  id: number;
  name: string;
  description: string | null;
  created_at: string;
  workspace_id: number;
  permissions: PolicyPermissionOut[];
  allowed_ips: AllowedIPOut[];
  hitl_webhook_url: string | null;
  agents: PolicyAgentOut[];
}

export interface AllowedIPIn {
  label: string;
  cidr: string;
  enabled?: boolean;
}

export interface AllowedIPOut {
  label: string;
  cidr: string;
  enabled: boolean;
}

export interface AgentIn {
  name: string;
  policy_ids?: number[];
  enabled: boolean;
  workspace_id: number;
  auth_type?: "api_key" | "oidc";
  owner_user_id?: number | null;
  tool_exposure_mode?: "full" | "search" | null;
}

export interface AgentOut {
  id: number;
  name: string;
  key_prefix: string;
  enabled: boolean;
  revoked_at?: string | null;
  last_seen_at?: string | null;
  created_at: string;
  workspace_id: number;
  policies: PolicyOut[];
  auth_type: "api_key" | "oidc";
  guid: string | null;
  mcp_url: string | null;
  owner_user_id: number | null;
  owner_username: string | null;
  tool_exposure_mode: "full" | "search" | null;
}

export interface AgentCreateOut extends AgentOut {
  api_key: string;
}

export interface AgentPermissionPreview {
  mcp_id: number;
  mcp_name: string;
  tools: string[];
}

export interface AuditEntry {
  id: string;
  ts: number;
  actor_type: string;
  actor_id: string | null;
  /** Agent name / admin username at event time. */
  actor_name: string | null;
  operation: string;
  /** Logical dataset: tool_activity, authentication, agent_change, ... */
  dataset: string;
  category: string;
  action: string;
  status: string;
  severity: string;
  reason: string | null;
  details: Record<string, unknown> | null;
  mcp_id: number | null;
  mcp_name: string | null;
  tool: string | null;
  object_type: string;
  object_id: string | null;
  object_name: string | null;
  duration_ms: number | null;
  ip: string | null;
  user_agent?: string | null;
  workspace_id: number | null;
  summary: string;
}

export interface AuditResponse {
  total: number;
  items: AuditEntry[];
  status_counts?: Record<string, number>;
}

export interface McpStatus {
  id: number;
  name: string;
  status: string;
  error: string | null;
  tools: number;
  last_seen: number | null;
}

export interface HealthOut {
  status: string;
  mcps: McpStatus[];
}

export interface CacheStats {
  entries: number;
  hits: number;
  misses: number;
}

export interface AuditFilter {
  actor_type?: string;
  actor_id?: string;
  operation?: string;
  dataset?: string;
  category?: string;
  action?: string;
  tool?: string;
  mcp_id?: number;
  workspace_id?: number;
  status?: string;
  severity?: string;
  ts_from?: number;
  ts_to?: number;
  limit: number;
  offset: number;
}

export interface TrustedCAOut {
  id: number;
  name: string;
  fingerprint: string;
  created_at: string;
}

export interface TrustedCADetailOut extends TrustedCAOut {
  content: string;
}

export interface TrustedCAIn {
  name: string;
  content: string;
}

export interface UserOut {
  id: number;
  username: string;
  display_name?: string | null;
  email?: string | null;
  enabled: boolean;
  created_at: string;
  workspace_count?: number;
}

export interface UserWorkspaceMembership {
  workspace_id: number;
  workspace_name: string;
  workspace_slug: string;
  role: "owner" | "admin" | "member";
}

export interface UserDetailOut extends UserOut {
  oidc_subject: string;
  updated_at: string;
  workspaces: UserWorkspaceMembership[];
}

export interface UserUpdateIn {
  enabled?: boolean;
  display_name?: string | null;
  email?: string | null;
}

export interface GroupIn {
  name: string;
  description?: string | null;
}

export interface GroupOut {
  id: number;
  name: string;
  slug: string;
  description: string | null;
  created_at: string;
  updated_at: string;
}

export interface GroupMemberIn {
  user_id: number;
  role?: "owner" | "member";
}

export interface GroupMemberOut {
  group_id: number;
  user_id: number;
  username: string;
  display_name: string | null;
  email: string | null;
  role: "owner" | "member";
  joined_at: string;
}

export interface ShareGroupIn {
  group_id: number;
  role?: "owner" | "admin" | "member";
}

export interface SettingOut {
  key: string;
  value: string;
  created_at: string;
  updated_at: string;
}

export interface SettingIn {
  value: string;
}

/** DB-backed config entry. Secrets always have `value: null` (write-only). */
export interface ConfigEntryOut {
  key: string;
  value: unknown | null;
  effective_value?: unknown | null;
  type: "string" | "int" | "float" | "bool" | "enum" | "string_list";
  section: string;
  section_label: string;
  description: string;
  label: string;
  order: number;
  wizard_group: string | null;
  visible_when: { key: string; equals: string } | null;
  secret: boolean;
  restart_required: boolean;
  optional?: boolean;
  ui_hidden: boolean;
  pending_restart?: boolean;
  choices: string[] | null;
  minimum?: number | null;
  maximum?: number | null;
  exclusive_minimum?: boolean;
  revision: number;
  updated_at: string | null;
  updated_by: string | null;
  configured: boolean;
  hint: string | null;
}

export interface ConfigListOut {
  revision: number;
  sections: string[];
  section_labels: Record<string, string>;
  wizard_groups: string[];
  entries: ConfigEntryOut[];
}

export interface ConfigUpdateOut {
  revision: number;
  applied: string[];
  applied_now: string[];
  restart_required: string[];
}

export interface AuditQueryResponse {
  success: boolean;
  rows: Record<string, unknown>[];
  count: number;
}
