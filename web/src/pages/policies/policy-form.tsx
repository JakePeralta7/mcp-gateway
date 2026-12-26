import {
  applyServerFieldErrors,
  RhfField,
  RhfTextareaField,
  RhfTextField,
  zodResolver,
} from "@ui/forms";
import { cn } from "@ui/lib/cn";
import { Badge } from "@ui/ui/Badge";
import { Button } from "@ui/ui/Button";
import { ApiErrorView } from "@ui/ui/ErrorState";
import { FormSection, RemoveButton } from "@ui/ui/Form";
import { CheckboxField, Field, Input, Select } from "@ui/ui/FormField";
import { Switch } from "@ui/ui/Switch";
import { Lock, Plus, ShieldAlert, Users } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { Controller, useForm, useWatch } from "react-hook-form";
import { z } from "zod";
import { ApiError } from "../../api/client";
import { errorDetail } from "../../api/errors";
import {
  useAgents,
  useAuthRole,
  useCreatePolicy,
  useMcpCatalog,
  useMcps,
  useUpdatePolicy,
} from "../../api/hooks";
import type { McpOut, PolicyOut } from "../../api/types";
import { McpToolsDialog } from "../../components/mcp/mcp-tools-dialog";
import { ToolMultiSelect } from "../../components/ui/tool-multi-select";
import { useWorkspace } from "../../contexts/workspace-context";
import {
  type IPDraft,
  isValidCidr,
  type PermissionDraft,
  type PolicyDraft,
  TOOL_CLASSES,
  toDraft,
  toPolicyInput,
} from "./policy-draft";

const FORM_ID = "policy-form";

/**
 * Zod mirror of `validateDraft` (policy-draft.ts), rule by rule and message
 * by message. The manual validator returned only the first failure as one
 * banner string; the schema reports every failure against its field instead
 * (the pilot's intended display change). `getMcpName` supplies the live MCP
 * name the old submit-time map lookup used, falling back to `MCP #<id>`.
 */
export type HighPrivilegeState = "high" | "standard" | "unknown";

export function buildPolicySchema(
  getMcpName: (mcpId: number) => string,
  highPrivilegeState: (mcpId: number) => HighPrivilegeState = () => "standard",
) {
  return z
    .object({
      name: z.string(),
      description: z.string(),
      perms: z.array(
        z.object({
          mcpId: z.number(),
          toolNames: z.array(z.string()),
          toolClassGrants: z
            .array(z.object({ toolClass: z.string(), requiresHitl: z.boolean() }))
            .optional(),
          allTools: z.boolean(),
          requiresHitl: z.boolean(),
          hitlOverrides: z.record(z.string(), z.boolean()),
        }),
      ),
      allowedIps: z.array(z.object({ label: z.string(), cidr: z.string(), enabled: z.boolean() })),
      useIpRestriction: z.boolean(),
      hitlWebhookUrl: z.string(),
      agentIds: z.array(z.number()),
    })
    .superRefine((draft, ctx) => {
      if (!draft.name.trim()) {
        ctx.addIssue({ code: "custom", path: ["name"], message: "Name is required." });
      }
      draft.perms.forEach((perm, index) => {
        if (perm.mcpId === 0) return;
        if (!perm.allTools && perm.toolNames.length === 0 && !(perm.toolClassGrants?.length ?? 0)) {
          ctx.addIssue({
            code: "custom",
            path: ["perms", index, "toolNames"],
            message: `${getMcpName(perm.mcpId)}: select at least one tool or choose "All tools".`,
          });
        }
        // Mirrors the server's D5 guardrail (api/policies._reject_high_privilege_wildcards)
        // so the rejection is visible before saving, not a 400 surprise. The
        // legacy tool_name "*" spelling is a whole-MCP wildcard server-side too.
        const wholeMcpWildcard = perm.allTools || perm.toolNames.includes("*");
        const privilege = highPrivilegeState(perm.mcpId);
        if (wholeMcpWildcard && privilege !== "standard") {
          // Reported on the Tools field because that is the visible control
          // owning the wildcard toggle (All tools lives in its popover).
          ctx.addIssue({
            code: "custom",
            path: ["perms", index, "toolNames"],
            message:
              privilege === "high"
                ? `${getMcpName(perm.mcpId)} is high privilege: whole-MCP wildcard grants ("All tools" or tool "*") are not allowed; select specific tools or a tool class.`
                : `${getMcpName(perm.mcpId)}: high-privilege status is unknown while the MCP catalog is unavailable; whole-MCP wildcards are blocked until it loads - select specific tools or a tool class.`,
          });
        }
      });
      if (!draft.useIpRestriction) return;
      draft.allowedIps.forEach((ip, index) => {
        if (!ip.label.trim()) {
          ctx.addIssue({
            code: "custom",
            path: ["allowedIps", index, "label"],
            message: "IP range label is required.",
          });
        }
        if (!ip.cidr.trim()) {
          ctx.addIssue({
            code: "custom",
            path: ["allowedIps", index, "cidr"],
            message: "CIDR is required for IP range.",
          });
        } else if (!isValidCidr(ip.cidr.trim())) {
          ctx.addIssue({
            code: "custom",
            path: ["allowedIps", index, "cidr"],
            message: `Invalid CIDR (or too broad /0): ${ip.cidr}`,
          });
        }
      });
    });
}

type PolicyFormValues = z.infer<ReturnType<typeof buildPolicySchema>>;

// Server (pydantic) field names -> form field names, per segment.
const SERVER_SEGMENT_MAP: Record<string, string> = {
  permissions: "perms",
  allowed_ips: "allowedIps",
  hitl_webhook_url: "hitlWebhookUrl",
  agent_ids: "agentIds",
  workspace_id: "workspaceId",
  mcp_id: "mcpId",
  tool_name: "toolNames",
  tool_class: "toolClassGrants",
  requires_hitl: "requiresHitl",
  hitl_overrides: "hitlOverrides",
  use_ip_restriction: "useIpRestriction",
};

function translateServerPath(path: string): string {
  return path
    .split(".")
    .map((segment) => SERVER_SEGMENT_MAP[segment] ?? segment)
    .join(".");
}

function normalizeFieldRecord(value: unknown): Record<string, string[]> | null {
  if (typeof value !== "object" || value === null) return null;
  const out: Record<string, string[]> = {};
  for (const [key, entry] of Object.entries(value)) {
    const messages =
      typeof entry === "string"
        ? [entry]
        : Array.isArray(entry)
          ? entry.filter((m) => typeof m === "string")
          : [];
    if (messages.length > 0) {
      const translated = translateServerPath(key);
      out[translated] = [...(out[translated] ?? []), ...messages];
    }
  }
  return Object.keys(out).length > 0 ? out : null;
}

/**
 * Extracts per-field server errors from a Gateway `ApiError`. Canonical
 * envelopes carry `errors = [{ field, code, detail }]` (the authoritative
 * shape) and the shared error derives a `fields` view from it. Returns null
 * when the error carries no usable field entries.
 */
export function serverFieldErrorsFromApiError(err: unknown): Record<string, string[]> | null {
  if (!(err instanceof ApiError)) return null;
  if (err.errors.length) {
    const out: Record<string, string[]> = {};
    for (const item of err.errors) {
      const segments = item.field.split(".");
      if (["body", "query", "path", "header", "cookie"].includes(segments[0])) segments.shift();
      if (segments.length === 0) continue;
      const key = translateServerPath(segments.join("."));
      out[key] = [...(out[key] ?? []), item.detail];
    }
    if (Object.keys(out).length > 0) return out;
  }
  return normalizeFieldRecord(err.fields);
}

/** Fields with a visible error slot/control in this form (mapper focus targets). */
function isVisibleFieldPath(path: string, values: PolicyDraft): boolean {
  const segments = path.split(".");
  if (segments.length === 1) {
    return (
      segments[0] === "name" || segments[0] === "description" || segments[0] === "hitlWebhookUrl"
    );
  }
  if (segments.length === 3 && segments[0] === "perms") {
    const index = Number(segments[1]);
    return (
      Number.isInteger(index) &&
      index >= 0 &&
      index < values.perms.length &&
      (segments[2] === "mcpId" || segments[2] === "toolNames" || segments[2] === "allTools")
    );
  }
  if (segments.length === 3 && segments[0] === "allowedIps") {
    const index = Number(segments[1]);
    return (
      Number.isInteger(index) &&
      index >= 0 &&
      index < values.allowedIps.length &&
      (segments[2] === "label" || segments[2] === "cidr")
    );
  }
  return false;
}

const SERVER_ERROR_ORDER = ["name", "description", "hitlWebhookUrl"];

/**
 * The migrated policy form body (T56 pilot). Lazy-loaded by the static
 * dialog shell in policy-form-dialog.tsx so react-hook-form + zod stay out
 * of the entry chunk. Owns the form state, validation, and submit mutation;
 * the shell owns the Dialog chrome and footer.
 */
export default function PolicyForm({
  policy,
  onSaved,
  onOpenChange,
  onSavingChange,
  onReadyChange,
}: {
  policy?: PolicyOut;
  onSaved: () => void;
  onOpenChange: (open: boolean) => void;
  onSavingChange: (saving: boolean) => void;
  onReadyChange: (ready: boolean) => void;
}) {
  const { workspace } = useWorkspace();
  const mcps = useMcps(workspace?.id ?? 0);
  const catalog = useMcpCatalog(workspace?.id);
  const refetchMcps = mcps.refetch;
  const agents = useAgents(workspace?.id ?? 0);
  const createPolicy = useCreatePolicy(workspace?.id);
  const updatePolicy = useUpdatePolicy(workspace?.id);
  const isEdit = policy !== undefined;
  const [saving, setSaving] = useState(false);
  const [serverError, setServerError] = useState<string | null>(null);
  const { isAdmin } = useAuthRole();
  const [inspectMcp, setInspectMcp] = useState<McpOut | null>(null);

  // Live MCP names for the per-permission tool rule (the old code built this
  // map at submit time from the same query data).
  const mcpNamesRef = useRef<Map<number, string>>(new Map());
  useEffect(() => {
    mcpNamesRef.current = new Map((mcps.data ?? []).map((m) => [m.id, m.name]));
  }, [mcps.data]);

  // Catalog high_privilege flags joined to configured MCPs by catalog_key,
  // kept in a ref for the submit-time schema (same pattern as mcpNamesRef).
  // While the catalog loads or fails, the state is "unknown": the schema then
  // blocks whole-MCP wildcards instead of silently assuming standard privilege.
  const highPrivilegeRef = useRef<(mcpId: number) => HighPrivilegeState>(() => "standard");
  useEffect(() => {
    const highKeys = new Set(
      (catalog.data ?? []).filter((entry) => entry.high_privilege).map((entry) => entry.key),
    );
    highPrivilegeRef.current = (mcpId) => {
      if (catalog.isLoading || catalog.isError) return "unknown";
      const key = (mcps.data ?? []).find((mcp) => mcp.id === mcpId)?.catalog_key;
      return key != null && highKeys.has(key) ? "high" : "standard";
    };
  }, [catalog.data, catalog.isLoading, catalog.isError, mcps.data]);

  const schema = useMemo(
    () =>
      buildPolicySchema(
        (mcpId) => mcpNamesRef.current.get(mcpId) ?? `MCP #${mcpId}`,
        (mcpId) => highPrivilegeRef.current(mcpId),
      ),
    [],
  );
  const form = useForm<PolicyFormValues>({
    resolver: zodResolver(schema),
    defaultValues: toDraft(policy),
  });
  const { control, reset } = form;

  // Mount == dialog open (the shell only renders this form while open, and
  // Radix unmounts it on close). Signal readiness so the shell footer leaves
  // its disabled fallback state, refresh tool options like the old open
  // effect did, and reset whenever the edit target changes under us.
  useEffect(() => {
    onReadyChange(true);
    return () => {
      onReadyChange(false);
      onSavingChange(false);
    };
  }, [onReadyChange, onSavingChange]);

  useEffect(() => {
    void refetchMcps();
  }, [refetchMcps]);

  useEffect(() => {
    reset(toDraft(policy));
    setServerError(null);
  }, [policy, reset]);

  useEffect(() => {
    onSavingChange(saving);
  }, [saving, onSavingChange]);

  const perms = useWatch({ control, name: "perms" }) ?? [];
  const allowedIps = useWatch({ control, name: "allowedIps" }) ?? [];
  const useIpRestriction = useWatch({ control, name: "useIpRestriction" });
  const agentIds = useWatch({ control, name: "agentIds" }) ?? [];

  const mcpById = (id: number): McpOut | undefined => (mcps.data ?? []).find((m) => m.id === id);
  const toolsFor = (id: number): string[] => mcpById(id)?.tools ?? [];
  const catalogUnavailable = catalog.isLoading || catalog.isError;
  const highPrivilegeKeys = new Set(
    (catalog.data ?? []).filter((entry) => entry.high_privilege).map((entry) => entry.key),
  );
  const highPrivilegeState = (id: number): HighPrivilegeState => {
    if (catalogUnavailable) return "unknown";
    const key = mcpById(id)?.catalog_key;
    return key != null && highPrivilegeKeys.has(key) ? "high" : "standard";
  };

  const onValid = async (values: PolicyFormValues) => {
    const body = toPolicyInput(values, workspace?.id ?? 0);
    setSaving(true);
    setServerError(null);
    try {
      if (isEdit && policy) {
        await updatePolicy.mutateAsync({ id: policy.id, body });
      } else {
        await createPolicy.mutateAsync(body);
      }
      onSaved();
      onOpenChange(false);
    } catch (err) {
      const fields = serverFieldErrorsFromApiError(err);
      const visible = fields
        ? Object.fromEntries(
            Object.entries(fields).filter(([path]) => isVisibleFieldPath(path, values)),
          )
        : null;
      if (visible && Object.keys(visible).length > 0) {
        applyServerFieldErrors(form, visible, { order: SERVER_ERROR_ORDER });
      } else {
        setServerError(errorDetail(err));
      }
    } finally {
      setSaving(false);
    }
  };

  const onInvalid = () => {
    // The manual form replaced its banner with the (first) validation
    // message; field errors now carry those messages, so the banner clears.
    setServerError(null);
  };

  return (
    <form
      id={FORM_ID}
      onSubmit={form.handleSubmit(onValid, onInvalid)}
      className="flex flex-col gap-6"
    >
      {serverError ? <p className="text-sm text-danger-700">{serverError}</p> : null}

      <FormSection title="General">
        <div className="space-y-4">
          <RhfTextField
            control={control}
            name="name"
            id="policy-name"
            label="Name"
            placeholder="Data Exporter"
            disabled={saving}
          />
          <RhfTextareaField
            control={control}
            name="description"
            id="policy-description"
            label="Description"
            hint="Describe the purpose of this policy."
            placeholder="Agents that can export data. Requires admin approval for sensitive operations."
            disabled={saving}
            rows={3}
          />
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
              const next = (mcps.data ?? []).find((m) => !perms.some((p) => p.mcpId === m.id));
              if (next) {
                form.setValue("perms", [
                  ...perms,
                  {
                    mcpId: next.id,
                    toolNames: [],
                    toolClassGrants: [],
                    allTools: false,
                    requiresHitl: false,
                    hitlOverrides: {},
                  },
                ]);
              }
            }}
            disabled={saving || !mcps.data?.length || perms.length >= (mcps.data?.length ?? 0)}
          >
            <Plus className="h-4 w-4" />
            Add MCP
          </Button>
        }
      >
        {catalog.isError ? (
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-warning-500/40 bg-warning-500/10 px-3 py-2 text-sm text-warning-700">
            <p>
              MCP catalog unavailable: high-privilege status is unknown, so whole-MCP wildcards are
              blocked until it loads.
            </p>
            <Button type="button" variant="ghost" size="sm" onClick={() => catalog.refetch()}>
              Retry
            </Button>
          </div>
        ) : catalog.isLoading ? (
          <p className="text-sm text-fg-muted">
            Loading MCP catalog... high-privilege status is unknown; whole-MCP wildcards are blocked
            until it loads.
          </p>
        ) : null}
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
        ) : perms.length === 0 ? (
          <p className="rounded border border-dashed border-border-default px-3 py-8 text-center text-sm text-fg-muted">
            No permissions. Click &quot;Add MCP&quot; to grant access to tools.
          </p>
        ) : (
          <div className="space-y-4">
            {perms.map((perm: PermissionDraft, index) => {
              const usedByOther = new Set(
                perms.map((p) => p.mcpId).filter((id) => id !== perm.mcpId),
              );
              const mcpName = mcpById(perm.mcpId)?.name ?? `MCP ${index + 1}`;
              const privilege = highPrivilegeState(perm.mcpId);
              const highPrivilege = privilege === "high";
              const classGrants = perm.toolClassGrants ?? [];
              const unknownClassGrants = classGrants.filter(
                (grant) => !(TOOL_CLASSES as readonly string[]).includes(grant.toolClass),
              );
              return (
                <div
                  key={index}
                  className="rounded-md border border-border-default bg-bg-muted p-4"
                >
                  <div className="mb-3 flex items-end gap-2">
                    <RhfField
                      control={control}
                      name={`perms.${index}.mcpId`}
                      id={`policy-mcp-${index}`}
                      label={index === 0 ? "MCP" : `MCP ${index + 1}`}
                      className="flex-1"
                    >
                      {(api) => (
                        <Select
                          ref={api.ref}
                          id={api.id}
                          name={api.name}
                          value={String(api.value)}
                          onChange={(e) => {
                            api.onChange(parseInt(e.target.value, 10));
                            form.setValue(`perms.${index}.toolNames`, []);
                            form.setValue(`perms.${index}.allTools`, false);
                            form.setValue(`perms.${index}.requiresHitl`, false);
                            form.setValue(`perms.${index}.hitlOverrides`, {});
                            form.setValue(`perms.${index}.toolClassGrants`, []);
                          }}
                          disabled={saving}
                          aria-invalid={api.invalid || undefined}
                          aria-describedby={api.describedBy}
                        >
                          <option value="0">Select MCP...</option>
                          {(mcps.data ?? []).map((m) => (
                            <option key={m.id} value={m.id} disabled={usedByOther.has(m.id)}>
                              {m.name}
                            </option>
                          ))}
                        </Select>
                      )}
                    </RhfField>
                    <RemoveButton
                      title={`Remove MCP permission ${index + 1}`}
                      onClick={() =>
                        form.setValue(
                          "perms",
                          perms.filter((_, i) => i !== index),
                        )
                      }
                      disabled={saving}
                    />
                  </div>
                  {highPrivilege ? (
                    <div className="mb-3 flex flex-wrap items-center gap-2">
                      <Badge variant="warning">
                        <ShieldAlert className="h-3.5 w-3.5" />
                        High privilege
                      </Badge>
                      <span className="text-xs text-fg-muted">
                        Whole-MCP wildcard grants are rejected by the server for this MCP.
                      </span>
                    </div>
                  ) : null}
                  <div className="space-y-3">
                    <Controller
                      control={control}
                      name={`perms.${index}.toolNames`}
                      render={({ field, fieldState }) => (
                        <Field
                          label="Tools"
                          {...(fieldState.error?.message
                            ? { error: fieldState.error.message }
                            : {})}
                        >
                          <ToolMultiSelect
                            aria-label={`Tools for ${mcpName}`}
                            tools={toolsFor(perm.mcpId)}
                            value={field.value ?? []}
                            allTools={perm.allTools}
                            allToolsDisabledReason={
                              privilege === "high"
                                ? "Whole-MCP wildcard grants are blocked for this high-privilege MCP. Select specific tools or use a tool class grant."
                                : privilege === "unknown"
                                  ? "High-privilege status is unknown while the MCP catalog is loading or unavailable. Retry the catalog, or select specific tools or a tool class."
                                  : undefined
                            }
                            onChange={(toolNames, allTools) => {
                              field.onChange(toolNames);
                              form.setValue(`perms.${index}.allTools`, allTools);
                            }}
                            disabled={saving || !mcpById(perm.mcpId)}
                          />
                        </Field>
                      )}
                    />
                    <fieldset
                      disabled={saving}
                      className="space-y-1 rounded-md border border-border-default bg-bg-inset p-2"
                    >
                      <legend className="sr-only">Tool class grants for {mcpName}</legend>
                      <p className="px-1 text-xs text-fg-muted">
                        Tool class grants apply to every tool in a class, including tools added
                        later. They are separate from the whole-MCP wildcard above.
                      </p>
                      <p className="px-1 text-xs text-fg-muted">
                        read = readOnlyHint; write = default/unannotated; destructive =
                        destructiveHint (destructive wins when both destructive and read-only hints
                        are set). Unannotated tools classify as write, never read.
                      </p>
                      {isAdmin && mcpById(perm.mcpId) ? (
                        <Button
                          type="button"
                          variant="ghost"
                          size="sm"
                          className="mx-1 self-start"
                          onClick={() => setInspectMcp(mcpById(perm.mcpId) ?? null)}
                        >
                          Inspect this MCP&apos;s tools
                        </Button>
                      ) : null}
                      {TOOL_CLASSES.map((toolClass) => {
                        const grant = classGrants.find((item) => item.toolClass === toolClass);
                        return (
                          <div
                            key={toolClass}
                            className="flex items-center justify-between gap-2 rounded px-1 py-1"
                          >
                            <CheckboxField
                              id={`policy-class-${index}-${toolClass}`}
                              label={`${toolClass} class for ${mcpName}`}
                              checked={grant !== undefined}
                              onChange={(checked) => {
                                form.setValue(
                                  `perms.${index}.toolClassGrants`,
                                  checked
                                    ? [
                                        ...classGrants.filter((g) => g.toolClass !== toolClass),
                                        { toolClass, requiresHitl: false },
                                      ]
                                    : classGrants.filter((g) => g.toolClass !== toolClass),
                                );
                              }}
                            />
                            {grant ? (
                              <Switch
                                aria-label={`Require approval for ${toolClass} class tools on ${mcpName}`}
                                checked={grant.requiresHitl}
                                onCheckedChange={(requiresHitl) =>
                                  form.setValue(
                                    `perms.${index}.toolClassGrants`,
                                    classGrants.map((g) =>
                                      g.toolClass === toolClass ? { ...g, requiresHitl } : g,
                                    ),
                                  )
                                }
                                disabled={saving}
                              />
                            ) : null}
                          </div>
                        );
                      })}
                      {unknownClassGrants.length > 0 ? (
                        <>
                          <p className="px-1 text-xs text-warning-700">
                            Unrecognized tool classes are preserved as-is and can only be removed
                            here; the server rejects them on save.
                          </p>
                          {unknownClassGrants.map((grant) => (
                            <div
                              key={grant.toolClass}
                              className="flex items-center justify-between gap-2 rounded px-1 py-1"
                            >
                              <span className="text-sm text-fg">
                                <span className="font-mono text-xs">{grant.toolClass}</span> class
                                for {mcpName}
                                <span className="text-fg-muted">
                                  {grant.requiresHitl
                                    ? " (unrecognized, requires approval)"
                                    : " (unrecognized)"}
                                </span>
                              </span>
                              <RemoveButton
                                title={`Remove unrecognized ${grant.toolClass} class grant for ${mcpName}`}
                                onClick={() =>
                                  form.setValue(
                                    `perms.${index}.toolClassGrants`,
                                    classGrants.filter((g) => g.toolClass !== grant.toolClass),
                                  )
                                }
                                disabled={saving}
                              />
                            </div>
                          ))}
                        </>
                      ) : null}
                    </fieldset>{" "}
                    <div className="flex items-center gap-2">
                      <Switch
                        aria-label={`Require human-in-the-loop approval for ${mcpName}`}
                        checked={perm.requiresHitl}
                        onCheckedChange={(requiresHitl) =>
                          form.setValue(`perms.${index}.requiresHitl`, requiresHitl)
                        }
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
                                aria-label={`Require approval for ${tool} on ${mcpName}`}
                                checked={checked}
                                onCheckedChange={(value) =>
                                  form.setValue(`perms.${index}.hitlOverrides`, {
                                    ...perm.hitlOverrides,
                                    [tool]: value,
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
          <fieldset className="flex gap-4">
            <legend className="sr-only">IP restriction mode</legend>
            {[
              { value: false, label: "No IP restrictions" },
              { value: true, label: "Restrict to specific IPs/CIDRs" },
            ].map((option) => (
              <label key={String(option.value)} className="flex items-center gap-2">
                <input
                  type="radio"
                  checked={useIpRestriction === option.value}
                  onChange={() => form.setValue("useIpRestriction", option.value)}
                  disabled={saving}
                  className="h-4 w-4"
                />
                <span className="text-sm text-fg">{option.label}</span>
              </label>
            ))}
          </fieldset>

          {useIpRestriction ? (
            <div className="space-y-3">
              {allowedIps.map((_ip: IPDraft, index) => (
                <div key={index} className="flex items-end gap-2">
                  <RhfTextField
                    control={control}
                    name={`allowedIps.${index}.label`}
                    id={`policy-ip-label-${index}`}
                    label={index === 0 ? "Label" : `Label ${index + 1}`}
                    placeholder="Corporate VPN"
                    disabled={saving}
                    className="flex-1"
                  />
                  <RhfField
                    control={control}
                    name={`allowedIps.${index}.cidr`}
                    id={`policy-ip-cidr-${index}`}
                    label={index === 0 ? "CIDR" : `CIDR ${index + 1}`}
                    className="flex-1"
                  >
                    {(api) => (
                      <Input
                        ref={api.ref}
                        id={api.id}
                        name={api.name}
                        value={api.value ?? ""}
                        onChange={api.onChange}
                        onBlur={api.onBlur}
                        placeholder="10.0.0.0/8"
                        disabled={saving}
                        className="font-mono"
                        aria-invalid={api.invalid || undefined}
                        aria-describedby={api.describedBy}
                      />
                    )}
                  </RhfField>
                  <RemoveButton
                    title={`Remove IP range ${index + 1}`}
                    onClick={() =>
                      form.setValue(
                        "allowedIps",
                        allowedIps.filter((_, i) => i !== index),
                      )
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
                  form.setValue("allowedIps", [
                    ...allowedIps,
                    { label: "", cidr: "", enabled: true },
                  ])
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
              const selected = agentIds.includes(agent.id);
              return (
                <button
                  key={agent.id}
                  type="button"
                  aria-pressed={selected}
                  onClick={() =>
                    form.setValue(
                      "agentIds",
                      selected ? agentIds.filter((id) => id !== agent.id) : [...agentIds, agent.id],
                    )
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
        <RhfTextField
          control={control}
          name="hitlWebhookUrl"
          id="policy-webhook-url"
          label="Webhook URL"
          hint="URL to send approval requests for tools marked with HITL."
          placeholder="https://your-approval-system.com/webhook"
          disabled={saving}
        />
      </FormSection>

      {inspectMcp ? (
        <McpToolsDialog key={inspectMcp.id} mcp={inspectMcp} onClose={() => setInspectMcp(null)} />
      ) : null}
    </form>
  );
}
