import { Alert } from "@ui/ui/Alert";
import { Button } from "@ui/ui/Button";
import { Dialog } from "@ui/ui/Dialog";
import { ConflictPanel } from "@ui/ui/ErrorState";
import { CheckboxField, Field, Input, Select, Textarea } from "@ui/ui/FormField";
import { Switch } from "@ui/ui/Switch";
import { Eye, EyeOff, Plus, RefreshCw, ShieldAlert, Trash2 } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import { errorDetail, isConflict } from "../../api/errors";
import { useConfig, useCreateCatalogEntry, useUpdateCatalogEntry } from "../../api/hooks";
import type { AdminCatalogEntryOut } from "../../api/types";
import { CatalogEntryBadges, HighPrivilegeWarning } from "./catalog-entry-badges";
import {
  type CatalogEntryDraft,
  type CatalogEnvDraft,
  type CatalogHeaderDraft,
  catalogEntryDraft,
  catalogEntryFromDraft,
  emptyCatalogEntryDraft,
  newCatalogEnvRow,
  newCatalogHeaderRow,
  validateCatalogEntryDraft,
} from "./catalog-entry-form";

function Section({
  title,
  description,
  children,
}: {
  title: string;
  description?: string;
  children: React.ReactNode;
}) {
  return (
    <section className="flex flex-col gap-3">
      <div>
        <h3 className="text-sm font-semibold text-fg">{title}</h3>
        {description ? <p className="mt-0.5 text-xs text-fg-muted">{description}</p> : null}
      </div>
      {children}
    </section>
  );
}

function SwitchRow({
  label,
  checked,
  onChange,
  hint,
  disabled = false,
}: {
  label: string;
  checked: boolean;
  onChange: (checked: boolean) => void;
  hint?: string;
  disabled?: boolean;
}) {
  return (
    <div className="flex items-start justify-between gap-4">
      <div className="min-w-0">
        <span className="text-sm font-medium text-fg">{label}</span>
        {hint ? <p className="mt-0.5 text-xs text-fg-muted">{hint}</p> : null}
      </div>
      <Switch aria-label={label} checked={checked} onCheckedChange={onChange} disabled={disabled} />
    </div>
  );
}

function RowError({ message }: { message?: string }) {
  if (!message) return null;
  return (
    <p role="alert" className="text-xs text-danger-700">
      {message}
    </p>
  );
}

/**
 * A 409 from a stale catalog revision. Not every 409 is a revision conflict
 * (a duplicate key create is also 409), and only this one keeps the draft and
 * offers a reload: the backend detail carries "expected N, current M".
 */
function isRevisionConflict(error: unknown): boolean {
  return (
    isConflict(error) &&
    /catalog changed concurrently|expected \d+, current \d+/i.test(errorDetail(error))
  );
}

/** Draft field -> validation error keys it can invalidate. */
const FIELD_ERROR_KEYS: Record<string, string[]> = {
  key: ["key"],
  name: ["name"],
  image: ["image"],
  transport: ["containerPort", "disableNetwork", "network"],
  containerPort: ["containerPort"],
  network: ["network"],
  disableNetwork: ["disableNetwork"],
  dataPath: ["dataPath"],
  toolAnnotations: ["toolAnnotations"],
};

export function CatalogEntryDialog({
  open,
  onOpenChange,
  entry,
  revision,
  onReload,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  entry?: AdminCatalogEntryOut;
  revision: number;
  onReload: () => void;
}) {
  const isEdit = entry !== undefined;
  const createEntry = useCreateCatalogEntry();
  const updateEntry = useUpdateCatalogEntry();
  const config = useConfig({ enabled: open });
  const saving = createEntry.isPending || updateEntry.isPending;

  // The gateway tier is addressed by the configured network name, not a
  // keyword: the backend validator only accepts mcp_gateway_network's value.
  const gatewayNetwork = useMemo(() => {
    const entry = config.data?.entries.find((item) => item.key === "mcp_gateway_network");
    const value = entry?.effective_value ?? entry?.value;
    return typeof value === "string" ? value.trim() : "";
  }, [config.data]);

  const [draft, setDraft] = useState<CatalogEntryDraft>(emptyCatalogEntryDraft);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [conflict, setConflict] = useState<string | null>(null);
  const [showHeaderValues, setShowHeaderValues] = useState(false);
  const seededRef = useRef<string | null>(null);

  useEffect(() => {
    if (!open) {
      seededRef.current = null;
      return;
    }
    const target = entry ? `edit:${entry.key}` : "create";
    // Seed on open/target change only: a catalog refetch must never wipe edits.
    if (seededRef.current === target) return;
    seededRef.current = target;
    setDraft(catalogEntryDraft(entry));
    setErrors({});
    setFormError(null);
    setConflict(null);
    setShowHeaderValues(false);
  }, [open, entry]);

  const clearErrors = (...keys: string[]) =>
    setErrors((current) => {
      const next = { ...current };
      let changed = false;
      for (const key of keys) {
        if (key in next) {
          delete next[key];
          changed = true;
        }
      }
      return changed ? next : current;
    });

  const clearRowErrors = (prefix: "env" | "header") =>
    setErrors((current) =>
      Object.fromEntries(Object.entries(current).filter(([key]) => !key.startsWith(`${prefix}-`))),
    );

  const patch = (next: Partial<CatalogEntryDraft>) => {
    setDraft((current) => ({ ...current, ...next }));
    setFormError(null);
    setConflict(null);
    const errorKeys = Object.keys(next).flatMap((field) => FIELD_ERROR_KEYS[field] ?? []);
    if (errorKeys.length > 0) clearErrors(...errorKeys);
  };

  const patchEnv = (index: number, next: Partial<CatalogEnvDraft>) => {
    setDraft((current) => ({
      ...current,
      env: current.env.map((row, rowIndex) => (rowIndex === index ? { ...row, ...next } : row)),
    }));
    setFormError(null);
    setConflict(null);
    clearErrors(`env-${index}-name`, `env-${index}-default`);
  };

  const patchHeader = (index: number, next: Partial<CatalogHeaderDraft>) => {
    setDraft((current) => ({
      ...current,
      headers: current.headers.map((row, rowIndex) =>
        rowIndex === index ? { ...row, ...next } : row,
      ),
    }));
    setFormError(null);
    setConflict(null);
    clearErrors(`header-${index}-name`);
  };

  const networkOptions = useMemo(() => {
    const options = [
      { value: "", label: "Automatic (transport default)" },
      { value: "none", label: "No network (none)" },
    ];
    if (gatewayNetwork) {
      options.push({ value: gatewayNetwork, label: "Gateway network" });
    }
    options.push(
      { value: "egress", label: "Egress network" },
      { value: "proxied", label: "Proxied network" },
    );
    if (draft.network && !options.some((option) => option.value === draft.network)) {
      options.push({ value: draft.network, label: `${draft.network} (stored network)` });
    }
    return options;
  }, [draft.network, gatewayNetwork]);

  const onSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    setFormError(null);
    setConflict(null);
    const nextErrors = validateCatalogEntryDraft(draft);
    setErrors(nextErrors);
    if (Object.keys(nextErrors).length > 0) return;

    const payload = catalogEntryFromDraft(draft);
    try {
      if (isEdit) {
        await updateEntry.mutateAsync({
          key: entry.key,
          entry: payload,
          expectedRevision: revision,
        });
        toast.success("Catalog entry updated");
      } else {
        await createEntry.mutateAsync({ entry: payload, expectedRevision: revision });
        toast.success("Catalog entry created");
      }
      onOpenChange(false);
    } catch (error) {
      if (isRevisionConflict(error)) {
        setConflict(errorDetail(error));
      } else if (isConflict(error)) {
        const detail = errorDetail(error);
        if (!isEdit && /already exists/i.test(detail)) {
          setErrors({
            key: "This key already exists. Edit the existing entry or choose another key.",
          });
        }
        setFormError(detail);
      } else {
        setFormError(errorDetail(error));
      }
    }
  };

  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      title={isEdit ? `Edit catalog entry ${entry.name}` : "New catalog entry"}
      description={
        isEdit
          ? "The key is immutable. Saving sends the loaded catalog revision; a concurrent change is reported instead of overwritten."
          : "Define an MCP preset that workspaces can add. All fields are validated against the catalog write schema before saving."
      }
      maxWidth="max-w-3xl"
      footer={
        <>
          <Button variant="secondary" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button type="submit" form="catalog-entry-form" loading={saving}>
            {isEdit ? "Save changes" : "Create entry"}
          </Button>
        </>
      }
    >
      <form id="catalog-entry-form" onSubmit={onSubmit} className="flex flex-col gap-5">
        {formError ? (
          <Alert variant="error" role="alert">
            {formError}
          </Alert>
        ) : null}
        {conflict ? (
          <div className="flex flex-col gap-2">
            <ConflictPanel>Catalog changed while you were editing. {conflict}</ConflictPanel>
            <div className="flex flex-wrap items-center gap-2">
              <Button type="button" size="sm" variant="secondary" onClick={onReload}>
                <RefreshCw className="h-3.5 w-3.5" />
                Reload catalog
              </Button>
              <span className="text-xs text-fg-muted">
                Your form values are kept. Review them and save again with the new revision.
              </span>
            </div>
          </div>
        ) : null}

        <Section title="Identity" description="The key is the stable catalog identifier.">
          <Field
            label="Key"
            htmlFor="catalog-key"
            error={errors.key}
            hint={
              isEdit
                ? "Keys are immutable after creation."
                : "2-100 lowercase letters, digits, hyphens or underscores."
            }
          >
            <Input
              id="catalog-key"
              value={draft.key}
              disabled={isEdit || saving}
              onChange={(event) => patch({ key: event.target.value })}
              placeholder="github"
            />
          </Field>
          <Field label="Display name" htmlFor="catalog-name" error={errors.name}>
            <Input
              id="catalog-name"
              value={draft.name}
              disabled={saving}
              onChange={(event) => patch({ name: event.target.value })}
              placeholder="GitHub"
            />
          </Field>
          <Field
            label="Description"
            htmlFor="catalog-description"
            hint="Shown in the catalog browser and the Add-MCP preset."
          >
            <Textarea
              id="catalog-description"
              rows={2}
              value={draft.description}
              disabled={saving}
              onChange={(event) => patch({ description: event.target.value })}
              placeholder="GitHub API access: issues, PRs, repos, and more."
            />
          </Field>
        </Section>

        <Section title="Runtime" description="Container image and launch command.">
          <Field
            label="Image"
            htmlFor="catalog-image"
            error={errors.image}
            hint="Shipped presets use a tag-only reference with an explicit tag (no digest pin); the backend validates the reference."
          >
            <Input
              id="catalog-image"
              value={draft.image}
              disabled={saving}
              onChange={(event) => patch({ image: event.target.value })}
              placeholder="ghcr.io/example/server:1.2.3"
            />
          </Field>
          <Field
            label="Command"
            htmlFor="catalog-command"
            hint="Optional command override: one argument per line."
          >
            <Textarea
              id="catalog-command"
              rows={2}
              value={draft.commandText}
              disabled={saving}
              onChange={(event) => patch({ commandText: event.target.value })}
              placeholder={"--transport\nstdio"}
            />
          </Field>
        </Section>

        <Section title="Transport and network">
          <div className="grid gap-3 sm:grid-cols-3">
            <Field label="Transport" htmlFor="catalog-transport">
              <Select
                id="catalog-transport"
                value={draft.transport}
                disabled={saving}
                onChange={(event) =>
                  patch({ transport: event.target.value === "http" ? "http" : "stdio" })
                }
              >
                <option value="stdio">stdio</option>
                <option value="http">HTTP</option>
              </Select>
            </Field>
            <Field
              label="Container port"
              htmlFor="catalog-port"
              error={errors.containerPort}
              hint="Required for HTTP."
            >
              <Input
                id="catalog-port"
                type="number"
                min={1}
                max={65535}
                value={draft.containerPort}
                disabled={saving}
                onChange={(event) => patch({ containerPort: event.target.value })}
                placeholder="8080"
              />
            </Field>
            <Field label="HTTP path" htmlFor="catalog-path">
              <Input
                id="catalog-path"
                value={draft.path}
                disabled={saving}
                onChange={(event) => patch({ path: event.target.value })}
                placeholder="/mcp"
              />
            </Field>
          </div>
          <Field
            label="Network tier"
            htmlFor="catalog-network"
            error={errors.network}
            hint="Automatic: no network for stdio, gateway network for HTTP. The gateway tier lets the container reach the gateway; egress and proxied isolate outbound access."
          >
            <Select
              id="catalog-network"
              value={draft.network}
              disabled={saving}
              onChange={(event) => patch({ network: event.target.value })}
            >
              {networkOptions.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </Select>
          </Field>
          <SwitchRow
            label="Publish port to host"
            checked={draft.publish}
            onChange={(checked) => patch({ publish: checked })}
            hint="HTTP entries only."
            disabled={saving}
          />
          <div>
            <SwitchRow
              label="Disable network"
              checked={draft.disableNetwork}
              onChange={(checked) => patch({ disableNetwork: checked })}
              hint="Runs the container with no network. Not supported for HTTP."
              disabled={saving || draft.transport === "http"}
            />
            <RowError message={errors.disableNetwork} />
          </div>
        </Section>

        <Section title="Persistence">
          <SwitchRow
            label="Persistent data volume"
            checked={draft.persistent}
            onChange={(checked) => patch({ persistent: checked })}
            hint="Mounts a named data volume so this MCP keeps state."
            disabled={saving}
          />
          <Field
            label="Data path"
            htmlFor="catalog-data-path"
            error={errors.dataPath}
            hint="Absolute container path; required in practice for a persistent entry."
          >
            <Input
              id="catalog-data-path"
              value={draft.dataPath}
              disabled={saving}
              onChange={(event) => patch({ dataPath: event.target.value })}
              placeholder="/data"
            />
          </Field>
        </Section>

        <Section
          title="Environment"
          description="Declare env vars here; values are entered per MCP when it is added to a workspace."
        >
          {draft.env.length === 0 ? (
            <p className="text-xs text-fg-muted">No env vars declared.</p>
          ) : (
            <div className="flex flex-col gap-3">
              {draft.env.map((row, index) => (
                <div
                  key={row.uid}
                  className="flex flex-col gap-2 rounded-md border border-border-default p-3"
                >
                  <div className="grid gap-2 sm:grid-cols-[1fr_1fr_auto]">
                    <Field label="Name" htmlFor={`catalog-env-name-${index}`}>
                      <Input
                        id={`catalog-env-name-${index}`}
                        value={row.name}
                        disabled={saving}
                        onChange={(event) => patchEnv(index, { name: event.target.value })}
                        placeholder="GITHUB_TOKEN"
                      />
                    </Field>
                    <Field label="Default" htmlFor={`catalog-env-default-${index}`}>
                      <Input
                        id={`catalog-env-default-${index}`}
                        value={row.default}
                        disabled={saving || row.secret}
                        onChange={(event) => patchEnv(index, { default: event.target.value })}
                        placeholder={row.secret ? "Secrets have no default" : "Optional default"}
                      />
                    </Field>
                    <div className="flex items-end pb-1">
                      <Button
                        type="button"
                        variant="ghost"
                        size="icon"
                        aria-label={`Remove env var ${row.name || index + 1}`}
                        disabled={saving}
                        onClick={() => {
                          setDraft((current) => ({
                            ...current,
                            env: current.env.filter((_, rowIndex) => rowIndex !== index),
                          }));
                          setFormError(null);
                          setConflict(null);
                          clearRowErrors("env");
                        }}
                      >
                        <Trash2 className="h-4 w-4" />
                      </Button>
                    </div>
                  </div>
                  <Field label="Description" htmlFor={`catalog-env-description-${index}`}>
                    <Input
                      id={`catalog-env-description-${index}`}
                      value={row.description}
                      disabled={saving}
                      onChange={(event) => patchEnv(index, { description: event.target.value })}
                      placeholder="What this variable configures"
                    />
                  </Field>
                  <div className="flex flex-wrap gap-4">
                    <CheckboxField
                      id={`catalog-env-required-${index}`}
                      label="Required"
                      checked={row.required}
                      onChange={(checked) => patchEnv(index, { required: checked })}
                    />
                    <CheckboxField
                      id={`catalog-env-secret-${index}`}
                      label="Secret"
                      checked={row.secret}
                      onChange={(checked) =>
                        patchEnv(index, { secret: checked, ...(checked ? { default: "" } : {}) })
                      }
                      hint="Masked; a secret cannot declare a default."
                    />
                  </div>
                  <RowError message={errors[`env-${index}-name`]} />
                  <RowError message={errors[`env-${index}-default`]} />
                </div>
              ))}
            </div>
          )}
          <Button
            type="button"
            variant="secondary"
            size="sm"
            disabled={saving}
            onClick={() =>
              setDraft((current) => ({
                ...current,
                env: [...current.env, newCatalogEnvRow()],
              }))
            }
          >
            <Plus className="h-3.5 w-3.5" />
            Add env var
          </Button>
        </Section>

        <Section
          title="Headers"
          description="HTTP request headers. Values may be literal credentials: they are masked by default and never logged."
        >
          {draft.headers.length === 0 ? (
            <p className="text-xs text-fg-muted">No headers.</p>
          ) : (
            <div className="flex flex-col gap-2">
              <div className="flex justify-end">
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  aria-pressed={showHeaderValues}
                  onClick={() => setShowHeaderValues((value) => !value)}
                >
                  {showHeaderValues ? (
                    <EyeOff className="h-3.5 w-3.5" />
                  ) : (
                    <Eye className="h-3.5 w-3.5" />
                  )}
                  {showHeaderValues ? "Hide values" : "Show values"}
                </Button>
              </div>
              {draft.headers.map((row, index) => (
                <div key={row.uid} className="grid gap-2 sm:grid-cols-[1fr_1fr_auto]">
                  <Input
                    aria-label={`Header ${index + 1} name`}
                    value={row.name}
                    disabled={saving}
                    onChange={(event) => patchHeader(index, { name: event.target.value })}
                    placeholder="Authorization"
                  />
                  <Input
                    aria-label={`Header ${index + 1} value`}
                    type={showHeaderValues ? "text" : "password"}
                    autoComplete="new-password"
                    value={row.value}
                    disabled={saving}
                    onChange={(event) => patchHeader(index, { value: event.target.value })}
                    placeholder="${ENV_VAR} or literal value"
                  />
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon"
                    aria-label={`Remove header ${row.name || index + 1}`}
                    disabled={saving}
                    onClick={() => {
                      setDraft((current) => ({
                        ...current,
                        headers: current.headers.filter((_, rowIndex) => rowIndex !== index),
                      }));
                      setFormError(null);
                      setConflict(null);
                      clearRowErrors("header");
                    }}
                  >
                    <Trash2 className="h-4 w-4" />
                  </Button>
                  <RowError message={errors[`header-${index}-name`]} />
                </div>
              ))}
            </div>
          )}
          <Button
            type="button"
            variant="secondary"
            size="sm"
            disabled={saving}
            onClick={() =>
              setDraft((current) => ({
                ...current,
                headers: [...current.headers, newCatalogHeaderRow()],
              }))
            }
          >
            <Plus className="h-3.5 w-3.5" />
            Add header
          </Button>
        </Section>

        <Section title="Advanced">
          <Field
            label="Tool annotations"
            htmlFor="catalog-annotations"
            error={errors.toolAnnotations}
            hint='JSON object: {"tool_name": {"readOnlyHint": true}}. Use "default" for every tool.'
          >
            <Textarea
              id="catalog-annotations"
              rows={4}
              className="font-mono"
              value={draft.toolAnnotations}
              disabled={saving}
              onChange={(event) => patch({ toolAnnotations: event.target.value })}
              placeholder={
                '{\n  "default": { "readOnlyHint": false },\n  "get_repository": { "readOnlyHint": true }\n}'
              }
            />
          </Field>
          <div>
            <SwitchRow
              label="High privilege"
              checked={draft.highPrivilege}
              onChange={(checked) => patch({ highPrivilege: checked })}
              hint="Marks a sensitive entry. Policies cannot grant it as a whole-MCP wildcard."
              disabled={saving}
            />
            {draft.highPrivilege ? (
              <p className="mt-1 flex items-start gap-1.5 text-xs text-warning-700">
                <ShieldAlert className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                Whole-MCP wildcard policy grants are rejected for this entry. Grant specific tools
                or tool classes.
              </p>
            ) : null}
          </div>
        </Section>

        <div className="rounded-md border border-border-default bg-bg-inset p-3">
          <p className="mb-2 text-xs font-medium text-fg-muted">Preview</p>
          <CatalogEntryBadges entry={catalogEntryFromDraft(draft)} />
          <HighPrivilegeWarning entry={catalogEntryFromDraft(draft)} className="mt-1.5" />
        </div>
      </form>
    </Dialog>
  );
}
