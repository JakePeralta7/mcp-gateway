import { cn } from "@ui/lib/cn";
import { Button } from "@ui/ui/Button";
import { Dialog } from "@ui/ui/Dialog";
import { ApiErrorView } from "@ui/ui/ErrorState";
import { FormFooter, FormSection, RemoveButton } from "@ui/ui/Form";
import { Field, Input, Select, Textarea } from "@ui/ui/FormField";
import { Switch } from "@ui/ui/Switch";
import { Lock, Plus, Users } from "lucide-react";
import { useEffect, useState } from "react";
import { useAgents, useCreatePolicy, useMcps, useUpdatePolicy } from "../../api/hooks";
import type { McpOut, PolicyOut } from "../../api/types";
import { ToolMultiSelect } from "../../components/ui/tool-multi-select";
import { useWorkspace } from "../../contexts/workspace-context";
import { errorDetail } from "../../lib/utils";
import {
  type IPDraft,
  type PermissionDraft,
  type PolicyDraft,
  toDraft,
  toPolicyInput,
  validateDraft,
} from "./policy-draft";

const FORM_ID = "policy-form";

export function PolicyFormDialog({
  open,
  onOpenChange,
  policy,
  onSaved,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  policy?: PolicyOut;
  onSaved: () => void;
}) {
  const { workspace } = useWorkspace();
  const mcps = useMcps(workspace?.id ?? 0);
  const refetchMcps = mcps.refetch;
  const agents = useAgents(workspace?.id ?? 0);
  const createPolicy = useCreatePolicy();
  const updatePolicy = useUpdatePolicy();
  const isEdit = policy !== undefined;
  const [draft, setDraft] = useState<PolicyDraft>(() => toDraft(policy));
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (open) {
      setDraft(toDraft(policy));
      setError(null);
    }
  }, [open, policy]);

  // Tool options come from live MCP connections, so refresh them whenever the
  // dialog opens instead of showing a stale list from before a reconnect.
  useEffect(() => {
    if (open) void refetchMcps();
  }, [open, refetchMcps]);

  const patch = (changes: Partial<PolicyDraft>) => setDraft((prev) => ({ ...prev, ...changes }));
  const patchPerm = (index: number, changes: Partial<PermissionDraft>) =>
    setDraft((prev) => ({
      ...prev,
      perms: prev.perms.map((p, i) => (i === index ? { ...p, ...changes } : p)),
    }));
  const patchIp = (index: number, changes: Partial<IPDraft>) =>
    setDraft((prev) => ({
      ...prev,
      allowedIps: prev.allowedIps.map((ip, i) => (i === index ? { ...ip, ...changes } : ip)),
    }));

  const mcpById = (id: number): McpOut | undefined => (mcps.data ?? []).find((m) => m.id === id);
  const toolsFor = (id: number): string[] => mcpById(id)?.tools ?? [];

  const onSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const mcpNames = new Map((mcps.data ?? []).map((m) => [m.id, m.name]));
    const validation = validateDraft(draft, mcpNames);
    if (validation) {
      setError(validation);
      return;
    }
    const body = toPolicyInput(draft, workspace?.id ?? 0);
    setSaving(true);
    setError(null);
    try {
      if (isEdit && policy) {
        await updatePolicy.mutateAsync({ id: policy.id, body });
      } else {
        await createPolicy.mutateAsync(body);
      }
      onSaved();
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
      title={isEdit ? "Edit policy" : "Create policy"}
      description={
        isEdit
          ? "Update policy name, description, permissions, and security settings."
          : "Create a new policy with tool permissions and security constraints."
      }
      maxWidth="max-w-2xl"
      footer={
        <FormFooter
          formId={FORM_ID}
          onCancel={() => onOpenChange(false)}
          saving={saving}
          submitLabel={isEdit ? "Update policy" : "Create policy"}
        />
      }
    >
      <form id={FORM_ID} onSubmit={onSubmit} className="flex flex-col gap-6">
        {error ? <p className="text-sm text-danger-700">{error}</p> : null}

        <FormSection title="General">
          <div className="space-y-4">
            <Field label="Name" htmlFor="policy-name">
              <Input
                id="policy-name"
                value={draft.name}
                onChange={(e) => patch({ name: e.target.value })}
                placeholder="Data Exporter"
                disabled={saving}
              />
            </Field>
            <Field
              label="Description"
              htmlFor="policy-description"
              hint="Describe the purpose of this policy."
            >
              <Textarea
                id="policy-description"
                value={draft.description}
                onChange={(e) => patch({ description: e.target.value })}
                placeholder="Agents that can export data. Requires admin approval for sensitive operations."
                disabled={saving}
                rows={3}
              />
            </Field>
          </div>
        </FormSection>

        <FormSection
          title="Tool Permissions"
          action={
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={() => {
                const next = (mcps.data ?? []).find(
                  (m) => !draft.perms.some((p) => p.mcpId === m.id),
                );
                if (next) {
                  patch({
                    perms: [
                      ...draft.perms,
                      {
                        mcpId: next.id,
                        toolNames: [],
                        allTools: false,
                        requiresHitl: false,
                        hitlOverrides: {},
                      },
                    ],
                  });
                }
              }}
              disabled={
                saving || !mcps.data?.length || draft.perms.length >= (mcps.data?.length ?? 0)
              }
            >
              <Plus className="h-4 w-4" />
              Add MCP
            </Button>
          }
        >
          {mcps.isError ? (
            <ApiErrorView
              error={mcps.error}
              title="Could not load MCPs"
              onRetry={() => mcps.refetch()}
            />
          ) : mcps.isLoading ? (
            <p className="text-sm text-fg-muted">Loading MCPs...</p>
          ) : !mcps.data?.length ? (
            <p className="text-sm text-fg-muted">No MCPs available. Create an MCP first.</p>
          ) : draft.perms.length === 0 ? (
            <p className="rounded border border-dashed border-border-default px-3 py-8 text-center text-sm text-fg-muted">
              No permissions. Click &quot;Add MCP&quot; to grant access to tools.
            </p>
          ) : (
            <div className="space-y-4">
              {draft.perms.map((perm, index) => {
                const usedByOther = new Set(
                  draft.perms.map((p) => p.mcpId).filter((id) => id !== perm.mcpId),
                );
                return (
                  <div
                    key={index}
                    className="rounded-md border border-border-default bg-bg-muted p-4"
                  >
                    <div className="mb-3 flex items-end gap-2">
                      <Field
                        label={index === 0 ? "MCP" : ""}
                        htmlFor={`policy-mcp-${index}`}
                        className="flex-1"
                      >
                        <Select
                          id={`policy-mcp-${index}`}
                          value={perm.mcpId.toString()}
                          onChange={(e) =>
                            patchPerm(index, {
                              mcpId: parseInt(e.target.value, 10),
                              toolNames: [],
                              allTools: false,
                              requiresHitl: false,
                              hitlOverrides: {},
                            })
                          }
                          disabled={saving}
                        >
                          <option value="0">Select MCP...</option>
                          {(mcps.data ?? []).map((m) => (
                            <option key={m.id} value={m.id} disabled={usedByOther.has(m.id)}>
                              {m.name}
                            </option>
                          ))}
                        </Select>
                      </Field>
                      <RemoveButton
                        onClick={() => patch({ perms: draft.perms.filter((_, i) => i !== index) })}
                        disabled={saving}
                      />
                    </div>
                    <div className="space-y-3">
                      <Field label="Tools">
                        <ToolMultiSelect
                          aria-label={`Tools for ${mcpById(perm.mcpId)?.name ?? "MCP"}`}
                          tools={toolsFor(perm.mcpId)}
                          value={perm.toolNames}
                          allTools={perm.allTools}
                          onChange={(toolNames, allTools) =>
                            patchPerm(index, { toolNames, allTools })
                          }
                          disabled={saving || !mcpById(perm.mcpId)}
                        />
                      </Field>
                      {perm.toolClassGrants && perm.toolClassGrants.length > 0 ? (
                        <p className="text-xs text-fg-muted">
                          Class grants preserved on save (read-only here):{" "}
                          {perm.toolClassGrants
                            .map((g) => `${g.toolClass} tools${g.requiresHitl ? " (HITL)" : ""}`)
                            .join(", ")}
                        </p>
                      ) : null}
                      <div className="flex items-center gap-2">
                        <Switch
                          aria-label="Require human-in-the-loop approval"
                          checked={perm.requiresHitl}
                          onCheckedChange={(requiresHitl) => patchPerm(index, { requiresHitl })}
                          disabled={saving}
                        />
                        <Lock className="h-4 w-4 text-danger-500" />
                        <span className="text-sm text-fg">
                          Require Human-in-the-Loop approval for all selected tools
                        </span>
                      </div>
                      {perm.allTools && perm.requiresHitl ? (
                        <p className="text-xs text-fg-muted">
                          With all tools selected, every tool requires approval; per-tool exemptions
                          are not supported.
                        </p>
                      ) : null}
                      {!perm.allTools && perm.toolNames.length > 0 ? (
                        <div className="space-y-1 rounded-md border border-border-default bg-bg-inset p-2">
                          <p className="px-1 text-xs text-fg-muted">
                            Per-tool approval overrides (otherwise follow the switch above):
                          </p>
                          {perm.toolNames.map((tool) => {
                            const checked = perm.hitlOverrides[tool] ?? perm.requiresHitl;
                            return (
                              <div
                                key={tool}
                                className="flex items-center justify-between gap-2 rounded px-1 py-1 text-sm text-fg"
                              >
                                <span className="truncate font-mono text-xs">{tool}</span>
                                <Switch
                                  aria-label={`Require approval for ${tool}`}
                                  checked={checked}
                                  onCheckedChange={(value) =>
                                    patchPerm(index, {
                                      hitlOverrides: { ...perm.hitlOverrides, [tool]: value },
                                    })
                                  }
                                  disabled={saving}
                                />
                              </div>
                            );
                          })}
                        </div>
                      ) : null}
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </FormSection>

        <FormSection title="IP Restrictions">
          <div className="space-y-4">
            <div className="flex gap-4">
              {[
                { value: false, label: "No IP restrictions" },
                { value: true, label: "Restrict to specific IPs/CIDRs" },
              ].map((option) => (
                <label key={String(option.value)} className="flex items-center gap-2">
                  <input
                    type="radio"
                    checked={draft.useIpRestriction === option.value}
                    onChange={() => patch({ useIpRestriction: option.value })}
                    disabled={saving}
                    className="h-4 w-4"
                  />
                  <span className="text-sm text-fg">{option.label}</span>
                </label>
              ))}
            </div>

            {draft.useIpRestriction ? (
              <div className="space-y-3">
                {draft.allowedIps.map((ip, index) => (
                  <div key={index} className="flex items-end gap-2">
                    <Field
                      label={index === 0 ? "Label" : ""}
                      htmlFor={`policy-ip-label-${index}`}
                      className="flex-1"
                    >
                      <Input
                        id={`policy-ip-label-${index}`}
                        value={ip.label}
                        onChange={(e) => patchIp(index, { label: e.target.value })}
                        placeholder="Corporate VPN"
                        disabled={saving}
                      />
                    </Field>
                    <Field
                      label={index === 0 ? "CIDR" : ""}
                      htmlFor={`policy-ip-cidr-${index}`}
                      className="flex-1"
                    >
                      <Input
                        id={`policy-ip-cidr-${index}`}
                        value={ip.cidr}
                        onChange={(e) => patchIp(index, { cidr: e.target.value })}
                        placeholder="10.0.0.0/8"
                        disabled={saving}
                        className="font-mono"
                      />
                    </Field>
                    <RemoveButton
                      onClick={() =>
                        patch({ allowedIps: draft.allowedIps.filter((_, i) => i !== index) })
                      }
                      disabled={saving}
                    />
                  </div>
                ))}
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  onClick={() =>
                    patch({
                      allowedIps: [...draft.allowedIps, { label: "", cidr: "", enabled: true }],
                    })
                  }
                  disabled={saving}
                >
                  <Plus className="h-4 w-4" />
                  Add IP Range
                </Button>
                <p className="text-xs text-fg-muted">
                  Agents assigned to this policy can only call tools from IPs matching these CIDR
                  ranges. Use /32 for single IPs.
                </p>
              </div>
            ) : null}
          </div>
        </FormSection>

        <FormSection title="Assigned Agents" icon={<Users className="mr-1 inline h-4 w-4" />}>
          <div className="flex max-h-48 flex-col gap-1 overflow-y-auto rounded-md border border-border-default bg-bg-inset p-2">
            {agents.isError ? (
              <ApiErrorView
                error={agents.error}
                title="Could not load agents"
                onRetry={() => agents.refetch()}
              />
            ) : (agents.data ?? []).length === 0 ? (
              <p className="px-2 py-3 text-center text-xs text-fg-faint">
                No agents in this workspace yet.
              </p>
            ) : (
              agents.data?.map((agent) => {
                const selected = draft.agentIds.includes(agent.id);
                return (
                  <button
                    key={agent.id}
                    type="button"
                    aria-pressed={selected}
                    onClick={() =>
                      patch({
                        agentIds: selected
                          ? draft.agentIds.filter((id) => id !== agent.id)
                          : [...draft.agentIds, agent.id],
                      })
                    }
                    className={cn(
                      "focus-ring flex items-center gap-2 rounded-md px-2 py-1.5 text-left text-sm transition-colors",
                      selected ? "bg-accent-50 text-accent-700" : "text-fg hover:bg-bg-muted",
                    )}
                  >
                    <span
                      className={cn(
                        "flex h-4 w-4 shrink-0 items-center justify-center rounded border text-xs",
                        selected
                          ? "border-accent-600 bg-accent-600 text-accent-fg"
                          : "border-border-strong",
                      )}
                    >
                      {selected ? "\u2713" : ""}
                    </span>
                    <span className="truncate">{agent.name}</span>
                    {!agent.enabled ? (
                      <span className="ml-auto text-caption text-fg-muted">disabled</span>
                    ) : null}
                  </button>
                );
              })
            )}
          </div>
          <p className="mt-1 text-xs text-fg-muted">
            Selected agents will inherit all permissions from this policy.
          </p>
        </FormSection>

        <FormSection title="HITL Webhook">
          <Field
            label="Webhook URL"
            htmlFor="policy-webhook-url"
            hint="URL to send approval requests for tools marked with HITL."
          >
            <Input
              id="policy-webhook-url"
              value={draft.hitlWebhookUrl}
              onChange={(e) => patch({ hitlWebhookUrl: e.target.value })}
              placeholder="https://your-approval-system.com/webhook"
              disabled={saving}
            />
          </Field>
        </FormSection>
      </form>
    </Dialog>
  );
}
