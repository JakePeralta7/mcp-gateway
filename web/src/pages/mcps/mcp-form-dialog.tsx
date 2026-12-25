import { Button } from "@ui/ui/Button";
import { Dialog } from "@ui/ui/Dialog";
import { ApiErrorView } from "@ui/ui/ErrorState";
import { Field, Input, Select, Textarea } from "@ui/ui/FormField";
import { Switch } from "@ui/ui/Switch";
import { Eye, EyeOff } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import { errorDetail } from "../../api/errors";
import { useCreateMcp, useMcpCatalog, useUpdateMcp } from "../../api/hooks";
import type { McpCatalogEntryOut, McpIn, McpOut } from "../../api/types";
import { useWorkspace } from "../../contexts/workspace-context";
import { CatalogEntryBadges, HighPrivilegeWarning } from "./catalog-entry-badges";

function without(set: ReadonlySet<string>, key: string): Set<string> {
  const next = new Set(set);
  next.delete(key);
  return next;
}

/** Catalog defaults for the env inputs; never a secret default (defense in depth). */
function catalogDefaults(entry: McpCatalogEntryOut): Record<string, string> {
  const defaults: Record<string, string> = {};
  for (const variable of entry.env ?? []) {
    if (variable.default && !variable.secret) defaults[variable.name] = variable.default;
  }
  return defaults;
}

export function McpFormDialog({
  open,
  onOpenChange,
  mcp,
  initialCatalogKey,
  onSaved,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  mcp?: McpOut;
  initialCatalogKey?: string;
  onSaved: () => void;
}) {
  const { workspace } = useWorkspace();
  const catalog = useMcpCatalog(workspace?.id);
  const createMcp = useCreateMcp(workspace?.id);
  const updateMcp = useUpdateMcp(workspace?.id);
  const isEdit = mcp !== undefined;
  const [saving, setSaving] = useState(false);

  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [enabled, setEnabled] = useState(true);
  const [catalogKey, setCatalogKey] = useState("");
  const [envValues, setEnvValues] = useState<Record<string, string>>({});
  const [error, setError] = useState<string | null>(null);
  // Secrets the admin explicitly asked to drop. Kept out of envValues so a
  // blank input can never mean "clear" by accident.
  const [clearSet, setClearSet] = useState<ReadonlySet<string>>(new Set());
  const [revealed, setRevealed] = useState<ReadonlySet<string>>(new Set());

  const catalogEntries = useMemo<McpCatalogEntryOut[]>(() => {
    const data = catalog.data as
      | McpCatalogEntryOut[]
      | { entries?: McpCatalogEntryOut[] }
      | undefined;
    return Array.isArray(data) ? data : (data?.entries ?? []);
  }, [catalog.data]);
  const preset = catalogEntries.find((item) => item.key === catalogKey);
  const redactedEnv = new Set(mcp?.redacted_env ?? []);
  // Seed the form only when the dialog opens or its target changes. Catalog
  // refetches previously re-ran the reset effect and wiped in-flight edits.
  const seededRef = useRef<string | null>(null);

  useEffect(() => {
    if (!open) {
      seededRef.current = null;
      return;
    }
    const target = isEdit ? `edit:${mcp?.id ?? "none"}` : `create:${initialCatalogKey ?? ""}`;
    if (seededRef.current === target) return;
    // A preset needs the catalog; wait for it without marking the target done.
    if (!isEdit && initialCatalogKey && catalogEntries.length === 0) return;
    seededRef.current = target;

    setName(mcp?.name ?? "");
    setDescription(mcp?.description ?? "");
    setEnabled(mcp?.enabled ?? true);
    setCatalogKey(mcp?.catalog_key ?? "");
    setError(null);
    setClearSet(new Set());
    setRevealed(new Set());

    if (isEdit && mcp?.container?.env) {
      // Secrets are deliberately absent here; they stay untouched unless typed.
      // Copied so typing never mutates the query cache.
      setEnvValues({ ...mcp.container.env });
    } else {
      setEnvValues({});
    }

    if (initialCatalogKey && !isEdit) {
      const entry = catalogEntries.find((item) => item.key === initialCatalogKey);
      if (entry) {
        setCatalogKey(initialCatalogKey);
        setName(entry.name);
        setDescription(entry.description);
        setEnvValues(catalogDefaults(entry));
      }
    }
  }, [open, mcp, initialCatalogKey, isEdit, catalogEntries]);

  const onSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    if (!name.trim()) {
      setError("Name is required.");
      return;
    }
    if (!catalogKey) {
      setError("Select an MCP from the catalog.");
      return;
    }

    const entry = catalogEntries.find((item) => item.key === catalogKey);
    if (entry?.env) {
      for (const v of entry.env) {
        const hasValue = Boolean(envValues[v.name]?.trim());
        // A stored secret is not in envValues (the API never returns it), so it
        // still satisfies "required" until the admin marks it for clearing.
        const storedSecret = Boolean(v.secret) && redactedEnv.has(v.name) && !clearSet.has(v.name);
        if (v.required && !hasValue && !storedSecret) {
          setError(`${v.name} is required.`);
          return;
        }
      }
    }

    const body: McpIn = {
      name: name.trim(),
      description: description.trim() ? description.trim() : undefined,
      catalog_key: catalogKey,
      workspace_id: workspace?.id ?? 0,
      enabled,
      env: Object.keys(envValues).length > 0 ? envValues : undefined,
      clear_secrets: clearSet.size > 0 ? [...clearSet] : undefined,
    };

    setSaving(true);
    try {
      if (isEdit && mcp) {
        await updateMcp.mutateAsync({ id: mcp.id, body });
        toast.success("MCP updated");
      } else {
        await createMcp.mutateAsync(body);
        toast.success("MCP created");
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
      title={isEdit ? `Edit MCP ${mcp?.name}` : "Add MCP"}
      description={
        isEdit
          ? "Update the display name, description, or enabled state."
          : "Pick an MCP from the catalog. It runs as its own Docker container."
      }
      footer={
        <>
          <Button variant="secondary" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button type="submit" form="mcp-form" loading={saving}>
            {isEdit ? "Save changes" : "Create MCP"}
          </Button>
        </>
      }
    >
      <form id="mcp-form" onSubmit={onSubmit} className="flex flex-col gap-4">
        {error ? (
          <p className="text-sm text-danger-700" role="alert">
            {error}
          </p>
        ) : null}

        {!isEdit ? (
          <Field
            label="Catalog entry"
            htmlFor="mcp-catalog"
            hint="Container image, command, and persistence are defined by the catalog entry."
          >
            {catalog.isError ? (
              <ApiErrorView
                error={catalog.error}
                title="Could not load catalog"
                onRetry={() => catalog.refetch()}
              />
            ) : (
              <Select
                id="mcp-catalog"
                value={catalogKey}
                onChange={(e) => {
                  const key = e.target.value;
                  const entry = catalogEntries.find((item) => item.key === key);
                  setCatalogKey(key);
                  if (entry) {
                    setName(entry.name);
                    setDescription(entry.description);
                    setEnvValues(catalogDefaults(entry));
                  }
                }}
                disabled={catalog.isLoading || saving}
              >
                <option value="">Select an MCP...</option>
                {catalogEntries.map((entry) => (
                  <option key={entry.key} value={entry.key}>
                    {entry.name}
                  </option>
                ))}
              </Select>
            )}
          </Field>
        ) : (
          <div className="flex flex-col gap-1.5">
            <span className="text-sm font-medium text-fg">Catalog entry</span>
            <div className="flex items-center gap-2 rounded-md border border-border-default bg-bg-inset px-3 py-2">
              <code className="font-mono text-xs text-fg-muted">{mcp?.catalog_key}</code>
              <span className="ml-auto rounded-md bg-bg-muted px-1.5 py-0.5 text-xs text-fg-muted">
                {mcp?.persistent ? "persistent" : "ephemeral"}
              </span>
            </div>
            <p className="text-xs text-fg-faint">
              The catalog entry cannot be changed after creation.
            </p>
          </div>
        )}

        {preset && !isEdit ? (
          <div className="rounded-md border border-border-default bg-bg-inset px-3 py-2 text-xs text-fg-muted">
            <div className="flex flex-wrap items-center gap-2">
              <p className="font-medium text-fg">{preset.name}</p>
              <code className="rounded bg-bg-muted px-1.5 py-0.5 font-mono text-caption text-fg-muted">
                {preset.key}
              </code>
            </div>
            <p className="mt-0.5">{preset.description}</p>
            <CatalogEntryBadges entry={preset} className="mt-1.5" />
            <HighPrivilegeWarning entry={preset} className="mt-1.5" />
            <code className="mt-1 block font-mono text-fg-faint">{preset.image}</code>
          </div>
        ) : null}

        <Field label="Name" htmlFor="mcp-name">
          <Input
            id="mcp-name"
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="memory"
            disabled={saving}
          />
        </Field>

        <Field label="Description" htmlFor="mcp-description">
          <Textarea
            id="mcp-description"
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            placeholder="Optional description"
            disabled={saving}
            rows={2}
          />
        </Field>

        {preset?.env?.length ? (
          <div className="flex flex-col gap-3">
            <span className="text-sm font-medium text-fg">Configuration</span>
            {preset.env.map((v) => {
              const isSecret = Boolean(v.secret);
              const isStored = isSecret && redactedEnv.has(v.name);
              const isCleared = clearSet.has(v.name);
              const value = envValues[v.name] ?? "";
              const isRevealed = revealed.has(v.name);
              // A stored secret has no value client-side; the placeholder is the
              // only cue that something is already configured.
              const placeholder = isStored
                ? isCleared
                  ? "will be cleared"
                  : "••••••••"
                : isSecret
                  ? ""
                  : (v.default ?? "");

              const hint = !isSecret
                ? v.description
                : isCleared
                  ? "Will be cleared when you save."
                  : isStored
                    ? "Set — leave blank to keep it."
                    : v.description;

              const clearControl =
                isSecret && isStored ? (
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    disabled={saving}
                    onClick={() =>
                      setClearSet(
                        isCleared ? without(clearSet, v.name) : new Set([...clearSet, v.name]),
                      )
                    }
                  >
                    {isCleared ? "Undo" : "Clear"}
                  </Button>
                ) : null;

              return (
                <Field key={v.name} label={v.name} htmlFor={`mcp-env-${v.name}`} hint={hint}>
                  <div className="relative">
                    <Input
                      id={`mcp-env-${v.name}`}
                      type={isSecret && !isRevealed ? "password" : "text"}
                      value={value}
                      onChange={(e) => {
                        setEnvValues({ ...envValues, [v.name]: e.target.value });
                        // Typing is an intent to set, which overrides a clear.
                        if (clearSet.has(v.name)) {
                          setClearSet(without(clearSet, v.name));
                        }
                      }}
                      placeholder={placeholder}
                      disabled={saving}
                      className={isSecret ? (isStored ? "pr-24" : "pr-9") : undefined}
                    />
                    {isSecret ? (
                      <div className="absolute inset-y-0 right-1 flex items-center gap-0.5">
                        <Button
                          type="button"
                          variant="ghost"
                          size="icon"
                          disabled={saving}
                          aria-label={isRevealed ? `Hide ${v.name}` : `Show ${v.name}`}
                          title={isRevealed ? "Hide value" : "Show value"}
                          onClick={() =>
                            setRevealed(
                              isRevealed
                                ? without(revealed, v.name)
                                : new Set([...revealed, v.name]),
                            )
                          }
                        >
                          {isRevealed ? (
                            <EyeOff className="h-4 w-4" />
                          ) : (
                            <Eye className="h-4 w-4" />
                          )}
                        </Button>
                        {clearControl}
                      </div>
                    ) : null}
                  </div>
                </Field>
              );
            })}
          </div>
        ) : null}

        <div className="flex items-center justify-between gap-3">
          <span className="text-sm font-medium text-fg">Enabled</span>
          <Switch aria-label="Enabled" checked={enabled} onCheckedChange={setEnabled} />
        </div>
      </form>
    </Dialog>
  );
}
