import { Bot, Copy, KeyRound, Link, Pencil, Plus, ShieldCheck, Trash2 } from "lucide-react";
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
import { Button } from "@ui";
import { ConfirmDialog, Dialog } from "@ui";
import { EmptyState } from "@ui";
import { PageHeader } from "@ui";
import { DeleteDialog, ResourceCard, useAsyncAction } from "../../components/ui/resource";
import { Switch } from "@ui";
import { type Column } from "@ui";
import { useCopy } from "../../lib/use-copy";
import { absoluteUrl, formatDateTime, truncate } from "../../lib/utils";
import { useWorkspace } from "../../contexts/workspace-context";
import { AgentFormDialog } from "./agent-form-dialog";

export function AgentsPage() {
  const { copy } = useCopy();
  const { workspace } = useWorkspace();
  const { canManage } = useWorkspaceRole(workspace?.id);
  const { isAdmin } = useAuthRole();
  const me = useMe();
  const agents = useAgents(workspace?.id ?? 0);
  const updateAgent = useUpdateAgent();
  const deleteAgent = useDeleteAgent();
  const rotateAgentKey = useRotateAgentKey();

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
  const [rotateTarget, setRotateTarget] = useState<AgentOut | null>(null);

  // Workspace admins/owners self-service their own agents; superadmins may
  // manage any agent. The read-only listing still shows all workspace agents.
  const canManageAgent = (agent: AgentOut): boolean =>
    canManage && (isAdmin || agent.owner_user_id === me.data?.id);

  const columns: Column<AgentOut>[] = [
    {
      key: "name",
      header: "Name",
      render: (a) => (
        <p className="font-medium text-fg">
          {a.name}
          {!isAdmin && a.owner_user_id === me.data?.id ? (
            <span className="ml-1 text-xs font-normal text-fg-muted">· you</span>
          ) : null}
        </p>
      ),
    },
    {
      key: "auth_type",
      header: "Auth",
      render: (a) => (
        <span className="inline-flex items-center gap-1 text-xs text-fg-muted">
          {a.auth_type === "oidc" ? <ShieldCheck className="h-3.5 w-3.5" /> : <KeyRound className="h-3.5 w-3.5" />}
          {a.auth_type === "oidc" ? "OIDC" : "API Key"}
        </span>
      ),
    },
    {
      key: "mcp_url",
      header: "MCP URL",
      render: (a) => {
        const mcpUrl = a.mcp_url ? absoluteUrl(a.mcp_url) : "";
        return mcpUrl ? (
          <button
            className="inline-flex items-center gap-1 text-xs text-accent-600 hover:underline"
            onClick={() => copy(mcpUrl)}
            title="Copy MCP URL"
          >
            <Link className="h-3 w-3" />
            {truncate(mcpUrl, 40)}
          </button>
        ) : (
          <span className="text-xs text-fg-subtle">—</span>
        );
      },
    },
    {
      key: "policies",
      header: "Policies",
      render: (a) =>
        a.policies.length > 0 ? (
          <div className="flex max-w-xs flex-wrap gap-1">
            {a.policies.map((p) => (
              <span
                key={p.id}
                className="rounded-md border border-border-default bg-bg-muted px-1.5 py-0.5 text-xs text-fg-muted"
              >
                {truncate(p.name, 18)}
              </span>
            ))}
          </div>
        ) : (
          <span className="text-xs text-fg-subtle">none</span>
        ),
    },
    {
      key: "last_seen",
      header: "Last seen",
      render: (a) => <span className="text-fg-muted">{formatDateTime(a.last_seen_at)}</span>,
    },
    {
      key: "enabled",
      header: "Enabled",
      render: (a) => (
        <Switch
          aria-label={`Enabled for ${a.name}`}
          checked={a.enabled}
          onCheckedChange={(v) => void toggleEnabled(a, v)}
          disabled={!canManageAgent(a)}
        />
      ),
    },
    {
      key: "actions",
      header: "Actions",
      className: "text-right",
      render: (a) => (
        <div className="flex items-center justify-end gap-1">
          {canManageAgent(a) ? (
            <>
              {a.auth_type !== "oidc" ? (
                <Button
                  variant="ghost"
                  size="icon"
                  title="Rotate API key"
                  onClick={() => setRotateTarget(a)}
                >
                  <KeyRound className="h-4 w-4" />
                </Button>
              ) : null}
              <Button variant="ghost" size="icon" title="Edit" onClick={() => setEditing(a)}>
                <Pencil className="h-4 w-4" />
              </Button>
              <Button
                variant="ghost"
                size="icon"
                title="Delete"
                onClick={() => setDeleting(a)}
              >
                <Trash2 className="h-4 w-4 text-danger-500" />
              </Button>
            </>
          ) : null}
        </div>
      ),
    },
  ];

  return (
    <div className="mx-auto flex max-w-6xl flex-col gap-6">
      <PageHeader
        title="Agents"
        description="MCP clients granted access to gateway tools"
        actions={
          canManage ? (
            <Button onClick={() => setCreateOpen(true)}>
              <Plus className="h-4 w-4" />
              Add agent
            </Button>
          ) : undefined
        }
      />

      <ResourceCard
        title="Agents"
        caption="Agents"
        countLabel={agents.isError ? "—" : `${agents.data?.length ?? 0} agent(s)`}
        columns={columns}
        rows={agents.data ?? []}
        rowKey={(a) => a.id}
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
      />

      <AgentFormDialog
        open={createOpen}
        onOpenChange={setCreateOpen}
        onSaved={(apiKey) => {
          if (apiKey) setNewKey(apiKey);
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
          onOpenChange={(open) => !open && setNewKey(null)}
          title="API key"
          description="Copy this key now. It will not be shown again."
          footer={
            <Button onClick={() => copy(newKey)}>
              <Copy className="h-4 w-4" />
              Copy key
            </Button>
          }
        >
          <div className="rounded-md border border-border-default bg-bg-inset p-3">
            <code className="block break-all font-mono text-xs text-fg">{newKey}</code>
          </div>
        </Dialog>
      ) : null}
    </div>
  );
}
