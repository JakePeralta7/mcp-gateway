import { Link } from "@tanstack/react-router";
import { Button } from "@ui/ui/Button";
import { Dialog } from "@ui/ui/Dialog";
import { Field, Input } from "@ui/ui/FormField";
import { Switch } from "@ui/ui/Switch";
import { useEffect, useState } from "react";
import { toast } from "sonner";
import { errorDetail } from "../../api/errors";
import { useAuthRole, useCreateAgent, useUpdateAgent, useUsers } from "../../api/hooks";
import type { AgentOut } from "../../api/types";
import { useWorkspace } from "../../contexts/workspace-context";

export function AgentFormDialog({
  open,
  onOpenChange,
  agent,
  onSaved,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  agent?: AgentOut;
  onSaved: (apiKey?: string, agent?: AgentOut) => void;
}) {
  const { workspace } = useWorkspace();
  const createAgent = useCreateAgent(workspace?.id);
  const updateAgent = useUpdateAgent(workspace?.id);
  const { isAdmin } = useAuthRole();
  // /api/admin/users is superadmin-only; non-admins don't need the owner picker.
  const { data: users } = useUsers(isAdmin);
  const isEdit = agent !== undefined;
  const [saving, setSaving] = useState(false);

  const [name, setName] = useState("");
  const [enabled, setEnabled] = useState(true);
  const [authType, setAuthType] = useState<"api_key" | "oidc">("api_key");
  const [ownerUserId, setOwnerUserId] = useState<number | "">("");
  const [toolExposure, setToolExposure] = useState<"full" | "search" | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (open) {
      setName(agent?.name ?? "");
      setEnabled(agent?.enabled ?? true);
      setAuthType(agent?.auth_type ?? "api_key");
      setOwnerUserId(agent?.owner_user_id ?? "");
      setToolExposure(agent?.tool_exposure_mode ?? null);
      setError(null);
    }
  }, [open, agent]);

  const onSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    if (!name.trim()) {
      setError("Name is required.");
      return;
    }
    if (isAdmin && authType === "oidc" && !ownerUserId) {
      setError("Owner is required for OIDC agents.");
      return;
    }

    setSaving(true);
    try {
      if (isEdit && agent) {
        await updateAgent.mutateAsync({
          id: agent.id,
          body: {
            name: name.trim(),
            enabled,
            auth_type: authType,
            workspace_id: workspace?.id ?? 0,
            owner_user_id: authType === "oidc" ? (ownerUserId as number) : null,
            tool_exposure_mode: toolExposure,
          },
        });
        toast.success("Agent updated");
        onSaved();
      } else {
        const created = await createAgent.mutateAsync({
          name: name.trim(),
          enabled,
          auth_type: authType,
          workspace_id: workspace?.id ?? 0,
          owner_user_id: authType === "oidc" ? (ownerUserId as number) : null,
          tool_exposure_mode: toolExposure,
        });
        toast.success("Agent created", {
          description: "Store the API key — it will not be shown again.",
        });
        onSaved(created.api_key, created);
      }
      onOpenChange(false);
    } catch (err) {
      setError(errorDetail(err));
    } finally {
      setSaving(false);
    }
  };

  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      title={isEdit ? `Edit agent ${agent?.name}` : "Add agent"}
      description="An agent is an MCP client that authenticates with the gateway."
      footer={
        <>
          <Button variant="secondary" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button type="submit" form="agent-form" loading={saving}>
            {isEdit ? "Save changes" : "Create agent"}
          </Button>
        </>
      }
    >
      <form id="agent-form" onSubmit={onSubmit} className="flex flex-col gap-4">
        <Field label="Name">
          <Input value={name} onChange={(e) => setName(e.target.value)} placeholder="my-agent" />
        </Field>
        <div className="flex flex-col gap-2">
          <label htmlFor="agent-auth-type" className="text-sm font-medium text-fg">
            Auth type
          </label>
          <select
            id="agent-auth-type"
            value={authType}
            onChange={(e) => setAuthType(e.target.value as "api_key" | "oidc")}
            className="rounded-md border border-border-default bg-bg-inset px-3 py-2 text-sm text-fg"
          >
            <option value="api_key">API Key</option>
            <option value="oidc">OIDC</option>
          </select>
          <p className="text-xs text-fg-muted">
            {authType === "api_key"
              ? "The agent authenticates with a gateway API key (Bearer token)."
              : "The agent authenticates via OIDC. The JWT user must match the owning user."}
          </p>
        </div>
        {authType === "oidc" && isAdmin ? (
          <div className="flex flex-col gap-2">
            <label htmlFor="agent-owner" className="text-sm font-medium text-fg">
              Owner
            </label>
            <select
              id="agent-owner"
              value={ownerUserId}
              onChange={(e) => setOwnerUserId(e.target.value ? Number(e.target.value) : "")}
              className="rounded-md border border-border-default bg-bg-inset px-3 py-2 text-sm text-fg"
            >
              <option value="">Select a user…</option>
              {users?.map((u) => (
                <option key={u.id} value={u.id}>
                  {u.display_name || u.username}
                  {u.email ? ` (${u.email})` : ""}
                </option>
              ))}
            </select>
            <p className="text-xs text-fg-muted">
              The OIDC JWT &lsquo;preferred_username&rsquo; must match this user.
            </p>
          </div>
        ) : null}
        {authType === "oidc" && !isAdmin ? (
          <p className="text-xs text-fg-muted">
            You will be the owner. The OIDC JWT &lsquo;preferred_username&rsquo; must match your
            username.
          </p>
        ) : null}
        {isEdit && agent ? (
          <div className="flex flex-col gap-2 rounded-md border border-border-default bg-bg-muted p-3">
            <div className="flex items-center justify-between gap-2">
              <span className="text-sm font-medium text-fg">Policies</span>
              <Link to="/policies" className="text-xs font-medium text-accent-600 hover:underline">
                Manage policies
              </Link>
            </div>
            {agent.policies.length === 0 ? (
              <p className="text-xs text-fg-muted">
                No policies assigned. This agent cannot call tools until a policy grants access.
              </p>
            ) : (
              <ul className="flex flex-wrap gap-1">
                {agent.policies.map((policy) => (
                  <li key={policy.id}>
                    <Link
                      to="/policies"
                      search={{ policy: policy.id }}
                      title={`Open policy ${policy.name}`}
                      className="inline-flex rounded-md border border-border-default bg-bg-surface px-2 py-0.5 text-xs text-fg hover:border-accent-400 hover:text-accent-700"
                    >
                      {policy.name}
                    </Link>
                  </li>
                ))}
              </ul>
            )}
            <p className="text-xs text-fg-muted">
              Read-only here: tool grants and agent assignment are edited from the policy editor.
            </p>
          </div>
        ) : null}
        <div className="flex flex-col gap-2">
          <label htmlFor="agent-tool-exposure" className="text-sm font-medium text-fg">
            Tool exposure
          </label>
          <select
            id="agent-tool-exposure"
            value={toolExposure ?? ""}
            onChange={(e) =>
              setToolExposure(e.target.value === "" ? null : (e.target.value as "full" | "search"))
            }
            className="rounded-md border border-border-default bg-bg-inset px-3 py-2 text-sm text-fg"
          >
            <option value="">Follow gateway default (full)</option>
            <option value="full">Full catalog</option>
            <option value="search">Search (dynamic discovery)</option>
          </select>
          <p className="text-xs text-fg-muted">
            Search advertises only the tool-search meta-tools; the full catalog is discovered on
            demand. Recommended for larger tool sets.
          </p>
        </div>
        <div className="flex items-center justify-between gap-3">
          <span className="text-sm font-medium text-fg">Enabled</span>
          <Switch aria-label="Enabled" checked={enabled} onCheckedChange={setEnabled} />
        </div>
        {error ? <p className="text-xs text-danger-700">{error}</p> : null}
      </form>
    </Dialog>
  );
}
