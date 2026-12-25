import { Link } from "@tanstack/react-router";
import { PageLayout } from "@ui/layout/PageLayout";
import { Alert } from "@ui/ui/Alert";
import { Badge } from "@ui/ui/Badge";
import { Button } from "@ui/ui/Button";
import { ConfirmDialog } from "@ui/ui/ConfirmDialog";
import { CopyButton } from "@ui/ui/CopyButton";
import type { Column } from "@ui/ui/DataTable";
import { Dialog } from "@ui/ui/Dialog";
import { EmptyState } from "@ui/ui/EmptyState";
import { StatusBadge } from "@ui/ui/StatusBadge";
import { Switch } from "@ui/ui/Switch";
import { Bot, KeyRound, Pencil, Plus, ShieldCheck, Trash2, Wrench } from "lucide-react";
import { useState } from "react";
import {
  useAgents,
  useAuthRole,
  useDeleteAgent,
  useMe,
  useRotateAgentKey,
  useUpdateAgent,
  useWorkspaceRole,
} from "../../api/hooks";
import type { AgentOut } from "../../api/types";
import { MobileRecordCard } from "../../components/ui/mobile-record-card";
import { DeleteDialog, ResourceCard, useAsyncAction } from "../../components/ui/resource";
import { useWorkspace } from "../../contexts/workspace-context";
import { absoluteUrl, countLabel, formatDateTime, truncate } from "../../lib/format";
import { AgentFormDialog } from "./agent-form-dialog";
import { AgentToolsPreviewDialog } from "./agent-tools-preview-dialog";
import { rotationReminderLabel } from "./rotation-reminder";

export function AgentsPage() {
  const { workspace } = useWorkspace();
  const { canManage } = useWorkspaceRole(workspace?.id);
  const { isAdmin } = useAuthRole();
  const me = useMe();
  const agents = useAgents(workspace?.id ?? 0);
  const updateAgent = useUpdateAgent(workspace?.id);
  const deleteAgent = useDeleteAgent(workspace?.id);
  const rotateAgentKey = useRotateAgentKey(workspace?.id);

  const { run: toggleEnabled } = useAsyncAction(
    (agent: AgentOut, enabled: boolean) =>
      updateAgent.mutateAsync({
        id: agent.id,
        // PUT replaces the whole agent: keep every mutable field so toggling
        // cannot clear the OIDC owner, exposure mode or policy assignments.
        body: {
          name: agent.name,
          enabled,
          auth_type: agent.auth_type,
          workspace_id: workspace?.id ?? 0,
          owner_user_id: agent.owner_user_id,
          tool_exposure_mode: agent.tool_exposure_mode as "full" | "search" | null,
          policy_ids: agent.policies.map((p) => p.id),
        },
      }),
    (agent, enabled) => `${agent.name} ${enabled ? "enabled" : "disabled"}`,
    "Failed to update agent",
  );
  const { run: rotate, pending: rotating } = useAsyncAction(
    (id: number) => rotateAgentKey.mutateAsync(id),
    "API key rotated",
    "Failed to rotate key",
  );

  const [createOpen, setCreateOpen] = useState(false);
  const [editing, setEditing] = useState<AgentOut | null>(null);
  const [deleting, setDeleting] = useState<AgentOut | null>(null);
  const [newKey, setNewKey] = useState<string | null>(null);
  const [createdAgent, setCreatedAgent] = useState<{ name: string } | null>(null);
  const [rotateTarget, setRotateTarget] = useState<AgentOut | null>(null);
  const [previewTarget, setPreviewTarget] = useState<AgentOut | null>(null);

  // Workspace admins/owners self-service their own agents; superadmins may
  // manage any agent. The read-only listing still shows all workspace agents.
  const canManageAgent = (agent: AgentOut): boolean =>
    canManage && (isAdmin || agent.owner_user_id === me.data?.id);

  const agentEnabled = (agent: AgentOut) => (
    <Switch
      aria-label={`Enabled for ${agent.name}`}
      checked={agent.enabled}
      onCheckedChange={(value) => void toggleEnabled(agent, value)}
      disabled={!canManageAgent(agent)}
    />
  );

  // D9 reminder-only: a due key still authenticates; the badge just nudges
  // the operator to use the rotate action.
  const agentRotationBadge = (agent: AgentOut) => {
    const label = rotationReminderLabel(agent);
    return label ? (
      <Badge variant="warning" className="mt-1">
        {label}
      </Badge>
    ) : null;
  };

  const agentActions = (agent: AgentOut) => (
    <div className="flex items-center justify-end gap-1">
      {/* The tools-preview route is admin-only on the backend, so the action
          is superadmin-only here too (workspace admins use /api/user). */}
      {isAdmin ? (
        <Button
          variant="ghost"
          size="icon"
          aria-label={`Preview tools for ${agent.name}`}
          title="Preview tools"
          onClick={() => setPreviewTarget(agent)}
        >
          <Wrench className="h-4 w-4" />
        </Button>
      ) : null}
      {canManageAgent(agent) ? (
        <>
          {agent.auth_type !== "oidc" ? (
            <Button
              variant="ghost"
              size="icon"
              aria-label={`Rotate API key for ${agent.name}`}
              title="Rotate API key"
              onClick={() => setRotateTarget(agent)}
            >
              <KeyRound className="h-4 w-4" />
            </Button>
          ) : null}
          <Button
            variant="ghost"
            size="icon"
            aria-label={`Edit ${agent.name}`}
            title="Edit"
            onClick={() => setEditing(agent)}
          >
            <Pencil className="h-4 w-4" />
          </Button>
          <Button
            variant="ghost"
            size="icon"
            aria-label={`Delete ${agent.name}`}
            title="Delete"
            onClick={() => setDeleting(agent)}
          >
            <Trash2 className="h-4 w-4 text-danger-500" />
          </Button>
        </>
      ) : null}
    </div>
  );

  const columns: Column<AgentOut>[] = [
    {
      id: "name",
      header: "Name",
      cell: (a) => (
        <div>
          <p className="font-medium text-fg">
            {a.name}
            {!isAdmin && a.owner_user_id === me.data?.id ? (
              <span className="ml-1 text-xs font-normal text-fg-muted">· you</span>
            ) : null}
          </p>
          {agentRotationBadge(a)}
        </div>
      ),
    },
    {
      id: "auth_type",
      header: "Auth",
      cell: (a) => (
        <span className="inline-flex items-center gap-1 text-xs text-fg-muted">
          {a.auth_type === "oidc" ? (
            <ShieldCheck className="h-3.5 w-3.5" />
          ) : (
            <KeyRound className="h-3.5 w-3.5" />
          )}
          {a.auth_type === "oidc" ? "OIDC" : "API Key"}
        </span>
      ),
    },
    {
      id: "mcp_url",
      header: "MCP URL",
      cell: (a) => {
        const mcpUrl = a.mcp_url ? absoluteUrl(a.mcp_url) : "";
        return mcpUrl ? (
          <div className="flex items-center gap-1 text-xs text-accent-600">
            <span className="truncate">{truncate(mcpUrl, 40)}</span>
            <CopyButton value={mcpUrl} label="MCP URL" />
          </div>
        ) : (
          <span className="text-xs text-fg-faint">—</span>
        );
      },
    },
    {
      id: "policies",
      header: "Policies",
      cell: (a) =>
        a.policies.length > 0 ? (
          <div className="flex max-w-xs flex-wrap gap-1">
            {a.policies.map((p) => (
              <Link
                key={p.id}
                to="/policies"
                search={{ policy: p.id }}
                title={`Open policy ${p.name}`}
                aria-label={`Open policy ${p.name}`}
                className="rounded-md border border-border-default bg-bg-muted px-1.5 py-0.5 text-xs text-fg-muted hover:border-accent-400 hover:text-accent-700"
              >
                {truncate(p.name, 18)}
              </Link>
            ))}
          </div>
        ) : (
          <span className="text-xs text-fg-faint">none</span>
        ),
    },
    {
      id: "last_seen",
      header: "Last seen",
      cell: (a) => <span className="text-fg-muted">{formatDateTime(a.last_seen_at)}</span>,
    },
    {
      id: "enabled",
      header: "Enabled",
      cell: agentEnabled,
    },
    {
      id: "actions",
      header: "Actions",
      className: "text-right",
      cell: agentActions,
    },
  ];

  return (
    <PageLayout
      title="Agents"
      subtitle={
        <>
          MCP clients granted access to gateway tools
          {workspace ? (
            <>
              {" in "}
              <Link
                to="/workspaces"
                aria-label={`Manage ${workspace.name}`}
                className="inline-flex align-middle"
              >
                <Badge variant="neutral" className="hover:border-accent-400 hover:text-accent-700">
                  {workspace.name}
                </Badge>
              </Link>
            </>
          ) : null}
        </>
      }
      actions={
        canManage ? (
          <Button onClick={() => setCreateOpen(true)}>
            <Plus className="h-4 w-4" />
            Add agent
          </Button>
        ) : undefined
      }
    >
      <div className="flex flex-col gap-6">
        <ResourceCard
          density="compact"
          caption="Agents"
          countLabel={agents.isError ? "—" : countLabel(agents.data?.length ?? 0, "agent")}
          columns={columns}
          data={agents.data ?? []}
          keyExtractor={(a) => a.id}
          loading={agents.isLoading}
          error={agents.error}
          onRetry={() => agents.refetch()}
          emptyState={
            <EmptyState
              icon={<Bot className="h-8 w-8" />}
              title="No agents yet"
              description="Create an agent and assign policies so it can call gateway tools."
              action={
                canManage ? (
                  <Button size="sm" onClick={() => setCreateOpen(true)}>
                    Add agent
                  </Button>
                ) : undefined
              }
            />
          }
          renderCard={(agent) => {
            const mcpUrl = agent.mcp_url ? absoluteUrl(agent.mcp_url) : "";
            return (
              <MobileRecordCard
                title={agent.name}
                subtitle={
                  <span className="inline-flex items-center gap-1">
                    {agent.auth_type === "oidc" ? (
                      <ShieldCheck className="h-3.5 w-3.5" />
                    ) : (
                      <KeyRound className="h-3.5 w-3.5" />
                    )}
                    {agent.auth_type === "oidc" ? "OIDC" : "API key"}
                    {!isAdmin && agent.owner_user_id === me.data?.id ? " · you" : null}
                  </span>
                }
                status={<StatusBadge status={agent.enabled ? "enabled" : "disabled"} />}
                meta={[
                  {
                    label: "Policies",
                    value:
                      agent.policies.length > 0 ? (
                        <span className="flex flex-wrap gap-1">
                          {agent.policies.map((policy) => (
                            <Link
                              key={policy.id}
                              to="/policies"
                              search={{ policy: policy.id }}
                              className="underline decoration-dotted underline-offset-2"
                            >
                              {policy.name}
                            </Link>
                          ))}
                        </span>
                      ) : (
                        "None"
                      ),
                  },
                  { label: "Last seen", value: formatDateTime(agent.last_seen_at) },
                ]}
                actions={
                  <>
                    {agentEnabled(agent)}
                    {agentActions(agent)}
                  </>
                }
              >
                {agentRotationBadge(agent)}
                {mcpUrl ? (
                  <div className="flex items-center gap-1 text-xs text-accent-600">
                    <span className="truncate" title={mcpUrl}>
                      {mcpUrl}
                    </span>
                    <CopyButton value={mcpUrl} label="MCP URL" />
                  </div>
                ) : null}
              </MobileRecordCard>
            );
          }}
        />

        <AgentFormDialog
          open={createOpen}
          onOpenChange={setCreateOpen}
          onSaved={(apiKey, agent) => {
            if (apiKey) {
              setCreatedAgent(agent ? { name: agent.name } : null);
              setNewKey(apiKey);
            }
          }}
        />

        {editing ? (
          <AgentFormDialog
            open
            onOpenChange={(open) => !open && setEditing(null)}
            agent={editing}
            onSaved={() => {}}
          />
        ) : null}

        <DeleteDialog
          target={deleting}
          onClose={() => setDeleting(null)}
          mutation={deleteAgent}
          title={(a) => `Delete ${a.name}?`}
          description={(a) => `Agent "${a.name}" will be removed and its API key revoked.`}
          successMessage="Agent deleted"
        />

        {rotateTarget ? (
          <ConfirmDialog
            open
            onOpenChange={(open) => !open && setRotateTarget(null)}
            title={`Rotate key for ${rotateTarget.name}?`}
            description="The current API key will be invalidated immediately."
            confirmLabel="Rotate key"
            loading={rotating}
            onConfirm={async () => {
              const result = await rotate(rotateTarget.id);
              if (result) {
                setNewKey(result.api_key);
                setRotateTarget(null);
              }
            }}
          />
        ) : null}

        {newKey ? (
          <Dialog
            open
            onOpenChange={(open) => {
              if (!open) {
                setNewKey(null);
                setCreatedAgent(null);
              }
            }}
            title="API key"
            description="Copy this key now. It will not be shown again."
            footer={<CopyButton value={newKey} label="API key" showLabel />}
          >
            <div className="rounded-md border border-border-default bg-bg-inset p-3">
              <code className="block break-all font-mono text-xs text-fg">{newKey}</code>
            </div>
            {createdAgent ? (
              <Alert variant="info" className="mt-3">
                <p className="font-medium">Next step: give {createdAgent.name} access</p>
                <p className="mt-1">
                  A new agent has no tool access until a policy is assigned.{" "}
                  {isAdmin ? (
                    <>
                      Open a policy in{" "}
                      <Link to="/policies" className="font-medium underline">
                        Policies
                      </Link>{" "}
                      and use its assigned-agents section, then check the result with{" "}
                      <span className="font-medium">Preview tools</span> on this page.
                    </>
                  ) : (
                    <>
                      Ask a superadmin to assign a policy from the{" "}
                      <Link to="/policies" className="font-medium underline">
                        Policies
                      </Link>{" "}
                      page; policy editing is limited to superadmins.
                    </>
                  )}
                </p>
              </Alert>
            ) : null}
          </Dialog>
        ) : null}

        <AgentToolsPreviewDialog agent={previewTarget} onClose={() => setPreviewTarget(null)} />
      </div>
    </PageLayout>
  );
}
