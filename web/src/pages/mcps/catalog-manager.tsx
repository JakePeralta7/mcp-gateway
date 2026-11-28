import { useEffect, useState } from "react";
import { Pencil, Plus, RefreshCw, Trash2 } from "lucide-react";
import {
  useAdminCatalog,
  useCreateCatalogEntry,
  useDeleteCatalogEntry,
  useReloadCatalog,
  useUpdateCatalogEntry,
} from "../../api/hooks";
import { ApiError } from "../../api/client";
import type { AdminCatalogEntryOut, EnvVarSpec, McpCatalogEntryOut } from "../../api/types";
import { Badge } from "@ui";
import { Button } from "@ui";
import { Card, CardBody, CardHeader } from "@ui";
import { ConfirmDialog, Dialog } from "@ui";
import { EmptyState } from "@ui";
import { ApiErrorView, ConflictPanel } from "@ui";
import { Field, Input, Select, Textarea } from "@ui";
import { FormSection } from "@ui";
import { RevisionBadge } from "@ui";
import { Switch } from "@ui";
import { DataTable, type Column } from "@ui";
import { useToast } from "../../components/ui/toast";
import { errorDetail, formatApiError, isConflict, isNotFound } from "../../lib/utils";

function blankEntry(): McpCatalogEntryOut {
  return {
    key: "",
    name: "",
    description: "",
    image: "",
    command: [],
    persistent: false,
    data_path: null,
    env: [],
    tool_annotations: {},
    transport: "stdio",
    container_port: null,
    path: "/mcp",
    publish: true,
    network: null,
    disable_network: false,
    headers: {},
  };
}

function cloneEntry(entry: McpCatalogEntryOut): McpCatalogEntryOut {
  // Copy only writable fields: admin metadata from GET is not part of the body.
  return {
    key: entry.key,
    name: entry.name,
    description: entry.description,
    image: entry.image,
    command: [...entry.command],
    persistent: entry.persistent,
    data_path: entry.data_path,
    env: entry.env.map((v) => ({ ...v })),
    tool_annotations: structuredClone(entry.tool_annotations),
    transport: entry.transport,
    container_port: entry.container_port,
    path: entry.path,
    publish: entry.publish,
    network: entry.network,
    disable_network: entry.disable_network,
    headers: { ...entry.headers },
  };
}

export function CatalogManager() {
  const { toast } = useToast();
  const catalog = useAdminCatalog();
  const create = useCreateCatalogEntry();
  const update = useUpdateCatalogEntry();
  const remove = useDeleteCatalogEntry();
  const reload = useReloadCatalog();
  const [editing, setEditing] = useState<AdminCatalogEntryOut | "new" | null>(null);
  const [deleting, setDeleting] = useState<AdminCatalogEntryOut | null>(null);
  const [conflictNotice, setConflictNotice] = useState<string | null>(null);
  const [deleteBlockers, setDeleteBlockers] = useState<string[]>([]);

  const revision = catalog.data?.revision ?? 0;

  const blockersFrom = (err: unknown): string[] | null => {
    if (!(err instanceof ApiError) || err.status !== 409) return null;
    const data = err.data as { code?: string; blockers?: unknown } | undefined;
    if (data?.code !== "catalog_in_use" || !Array.isArray(data.blockers)) return null;
    return data.blockers.filter((name): name is string => typeof name === "string");
  };

  const reseedAfterConflict = async () => {
    await catalog.refetch();
    setEditing(null);
    setConflictNotice("Server values loaded; unsaved changes discarded.");
  };

  const save = async (entry: McpCatalogEntryOut) => {
    const isNew = editing === "new";
    try {
      if (isNew) {
        await create.mutateAsync({ entry, expectedRevision: revision });
        toast("success", "Catalog entry created");
      } else if (editing) {
        await update.mutateAsync({
          key: editing.key,
          entry,
          expectedRevision: revision,
        });
        toast("success", "Catalog entry updated");
      }
      setEditing(null);
      setConflictNotice(null);
    } catch (err) {
      if (isConflict(err) || isNotFound(err)) {
        await reseedAfterConflict();
      }
      throw err;
    }
  };

  const confirmDelete = async () => {
    if (!deleting) return;
    try {
      await remove.mutateAsync({ key: deleting.key, expectedRevision: revision });
      toast("success", "Catalog entry deleted");
      setDeleting(null);
      setDeleteBlockers([]);
    } catch (err) {
      const blockers = blockersFrom(err);
      if (blockers) {
        // This 409 is an in-use guard, not a stale revision: keep the dialog
        // open and name the MCPs that must be removed first.
        setDeleteBlockers(blockers);
        toast("error", "Catalog entry is in use", blockers.join(", "));
        return;
      }
      if (isConflict(err) || isNotFound(err)) {
        await reseedAfterConflict();
      }
      toast("error", "Could not delete catalog entry", formatApiError(err).message);
    }
  };

  const columns: Column<AdminCatalogEntryOut>[] = [
    {
      key: "key",
      header: "Key",
      render: (row) => <code className="text-xs text-fg">{row.key}</code>,
    },
    { key: "name", header: "Name", render: (row) => row.name },
    {
      key: "image",
      header: "Image",
      render: (row) => <code className="text-xs text-fg-muted">{row.image}</code>,
    },
    {
      key: "transport",
      header: "Transport",
      render: (row) => <Badge tone="neutral">{row.transport}</Badge>,
    },
    {
      key: "source",
      header: "Source",
      render: (row) => (
        <div className="flex items-center gap-1.5">
          <Badge tone={row.source === "builtin" ? "neutral" : "success"}>{row.source}</Badge>
          {row.drifted ? <Badge tone="warn">changed from shipped default</Badge> : null}
        </div>
      ),
    },
    {
      key: "actions",
      header: "",
      render: (row) => (
        <div className="flex items-center gap-1">
          <Button
            variant="ghost"
            size="icon"
            aria-label={`Edit ${row.key}`}
            title="Edit entry"
            onClick={() => setEditing(row)}
          >
            <Pencil className="h-4 w-4" />
          </Button>
          <Button
            variant="ghost"
            size="icon"
            aria-label={`Delete ${row.key}`}
            title="Delete entry"
            onClick={() => {
              setDeleteBlockers([]);
              setDeleting(row);
            }}
          >
            <Trash2 className="h-4 w-4 text-danger-500" />
          </Button>
        </div>
      ),
    },
  ];

  return (
    <Card>
      <CardHeader
        title="Catalog management"
        description="Presets are stored in Postgres. Changes apply to running MCPs on the next reconcile."
        actions={
          <div className="flex items-center gap-2">
            <RevisionBadge revision={revision} label="Catalog revision" />
            <Button
              size="sm"
              variant="secondary"
              loading={reload.isPending}
              onClick={async () => {
                try {
                  await reload.mutateAsync();
                  await catalog.refetch();
                  toast("success", "Catalog reloaded");
                } catch (err) {
                  toast("error", "Reload failed", errorDetail(err));
                }
              }}
            >
              <RefreshCw className="mr-1.5 h-3.5 w-3.5" aria-hidden="true" />
              Reload from DB
            </Button>
            <Button size="sm" onClick={() => setEditing("new")}>
              <Plus className="mr-1.5 h-3.5 w-3.5" aria-hidden="true" />
              New entry
            </Button>
          </div>
        }
      />
      <CardBody>
        {conflictNotice ? <ConflictPanel>{conflictNotice}</ConflictPanel> : null}
        {catalog.isError ? (
          <ApiErrorView
            error={catalog.error}
            title="Could not load catalog"
            onRetry={() => void catalog.refetch()}
          />
        ) : (
          <DataTable
            rows={catalog.data?.entries ?? []}
            columns={columns}
            rowKey={(row) => row.key}
            loading={catalog.isLoading}
            caption="MCP catalog entries"
            emptyState={<EmptyState title="No catalog entries" />}
          />
        )}
      </CardBody>

      {editing ? (
        <CatalogEntryDialog
          entry={editing === "new" ? null : editing}
          pending={create.isPending || update.isPending}
          onClose={() => setEditing(null)}
          onSave={save}
        />
      ) : null}

      <ConfirmDialog
        open={deleting !== null}
        onOpenChange={(open) => {
          if (!open) {
            setDeleting(null);
            setDeleteBlockers([]);
          }
        }}
        title={`Delete catalog entry ${deleting?.key ?? ""}?`}
        description="Remove this preset from the catalog. This action cannot be undone."
        error={
          deleteBlockers.length > 0 ? (
            <div role="alert" className="rounded-lg border border-warn-500/40 bg-warn-500/10 p-3">
              <p className="text-sm font-medium text-fg">Remove these MCPs first:</p>
              <ul className="mt-1 list-disc pl-5 text-sm text-fg-muted">
                {deleteBlockers.map((name) => (
                  <li key={name}>{name}</li>
                ))}
              </ul>
            </div>
          ) : undefined
        }
        confirmLabel="Delete entry"
        loading={remove.isPending}
        onConfirm={() => void confirmDelete()}
      />
    </Card>
  );
}

function CatalogEntryDialog({
  entry,
  pending,
  onClose,
  onSave,
}: {
  entry: AdminCatalogEntryOut | null;
  pending: boolean;
  onClose: () => void;
  onSave: (entry: McpCatalogEntryOut) => Promise<void>;
}) {
  const [draft, setDraft] = useState<McpCatalogEntryOut>(() =>
    entry ? cloneEntry(entry) : blankEntry(),
  );
  const [commandText, setCommandText] = useState((entry?.command ?? []).join("\n"));
  const [annotationsText, setAnnotationsText] = useState(
    JSON.stringify(entry?.tool_annotations ?? {}, null, 2),
  );
  const [headersText, setHeadersText] = useState(JSON.stringify(entry?.headers ?? {}, null, 2));
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setDraft(entry ? cloneEntry(entry) : blankEntry());
    setCommandText((entry?.command ?? []).join("\n"));
    setAnnotationsText(JSON.stringify(entry?.tool_annotations ?? {}, null, 2));
    setHeadersText(JSON.stringify(entry?.headers ?? {}, null, 2));
    setError(null);
  }, [entry]);

  const set = <K extends keyof McpCatalogEntryOut>(key: K, value: McpCatalogEntryOut[K]) =>
    setDraft((prev) => ({ ...prev, [key]: value }));

  const submit = async () => {
    setError(null);
    if (!draft.key.trim() || !draft.name.trim() || !draft.image.trim()) {
      setError("Key, name and image are required.");
      return;
    }
    let annotations: Record<string, Record<string, boolean>>;
    let headers: Record<string, string>;
    try {
      annotations = JSON.parse(annotationsText || "{}");
      headers = JSON.parse(headersText || "{}");
      if (!annotations || typeof annotations !== "object" || Array.isArray(annotations)) {
        throw new Error("tool annotations must be a JSON object");
      }
      if (!headers || typeof headers !== "object" || Array.isArray(headers)) {
        throw new Error("headers must be a JSON object");
      }
    } catch (err) {
      setError(errorDetail(err));
      return;
    }
    try {
      await onSave({
        ...draft,
        key: draft.key.trim(),
        name: draft.name.trim(),
        image: draft.image.trim(),
        command: commandText
          .split("\n")
          .map((line) => line.trim())
          .filter(Boolean),
        tool_annotations: annotations,
        headers,
        container_port: draft.transport === "http" ? draft.container_port : null,
        // http entries cannot disable networking; guard against a stale draft.
        disable_network: draft.transport === "http" ? false : draft.disable_network,
      });
    } catch (err) {
      setError(errorDetail(err));
    }
  };

  const envRow = (spec: EnvVarSpec, index: number) => (
    <div key={index} className="grid gap-2 rounded-lg border border-border-default p-3 md:grid-cols-4">
      <Field label="Name" htmlFor={`env-name-${index}`}>
        <Input
          id={`env-name-${index}`}
          value={spec.name}
          placeholder="API_TOKEN"
          onChange={(e) => {
            const env = [...draft.env];
            env[index] = { ...spec, name: e.target.value };
            set("env", env);
          }}
        />
      </Field>
      <Field label="Description" htmlFor={`env-description-${index}`}>
        <Input
          id={`env-description-${index}`}
          value={spec.description ?? ""}
          onChange={(e) => {
            const env = [...draft.env];
            env[index] = { ...spec, description: e.target.value };
            set("env", env);
          }}
        />
      </Field>
      <Field
        label="Default"
        htmlFor={`env-default-${index}`}
        hint={spec.secret ? "Secrets cannot have a default" : undefined}
      >
        <Input
          id={`env-default-${index}`}
          value={spec.default ?? ""}
          disabled={spec.secret}
          onChange={(e) => {
            const env = [...draft.env];
            env[index] = { ...spec, default: e.target.value };
            set("env", env);
          }}
        />
      </Field>
      <div className="flex items-end gap-4 pb-2">
        <label className="flex items-center gap-2 text-xs text-fg">
          <input
            type="checkbox"
            checked={spec.required}
            onChange={(e) => {
              const env = [...draft.env];
              env[index] = { ...spec, required: e.target.checked };
              set("env", env);
            }}
          />
          Required
        </label>
        <label className="flex items-center gap-2 text-xs text-fg">
          <input
            type="checkbox"
            checked={Boolean(spec.secret)}
            onChange={(e) => {
              const env = [...draft.env];
              env[index] = {
                ...spec,
                secret: e.target.checked,
                default: e.target.checked ? null : spec.default,
              };
              set("env", env);
            }}
          />
          Secret
        </label>
        <Button
          type="button"
          variant="ghost"
          size="icon"
          aria-label={`Remove ${spec.name || "env var"}`}
          onClick={() => set("env", draft.env.filter((_, i) => i !== index))}
        >
          <Trash2 className="h-4 w-4 text-danger-500" />
        </Button>
      </div>
    </div>
  );

  return (
    <Dialog
      open
      onOpenChange={(open) => !open && onClose()}
      title={entry ? `Edit ${entry.key}` : "New catalog entry"}
      description="The database is the source of truth. Changes hot-reload across replicas."
      maxWidth="max-w-4xl"
      footer={
        <div className="flex justify-end gap-2">
          <Button variant="secondary" onClick={onClose}>
            Cancel
          </Button>
          <Button onClick={submit} loading={pending}>
            Save entry
          </Button>
        </div>
      }
    >
      <div className="flex flex-col gap-5">
        {error ? (
          <p role="alert" className="text-xs text-danger-500">
            {error}
          </p>
        ) : null}
        {entry?.drifted ? (
          <p className="rounded-lg bg-warn-500/10 p-3 text-xs text-warn-700">
            This built-in entry differs from the shipped default.
          </p>
        ) : null}

        <FormSection title="Identity">
          <div className="grid gap-3 md:grid-cols-2">
            <Field label="Key" htmlFor="catalog-key" hint="Immutable after creation">
              <Input
                id="catalog-key"
                value={draft.key}
                disabled={entry != null}
                placeholder="my-mcp"
                onChange={(e) => set("key", e.target.value)}
              />
            </Field>
            <Field label="Name" htmlFor="catalog-name">
              <Input
                id="catalog-name"
                value={draft.name}
                onChange={(e) => set("name", e.target.value)}
              />
            </Field>
          </div>
          <Field label="Description" htmlFor="catalog-description">
            <Input
              id="catalog-description"
              value={draft.description}
              onChange={(e) => set("description", e.target.value)}
            />
          </Field>
        </FormSection>

        <FormSection title="Container">
          <Field label="Image" htmlFor="catalog-image">
            <Input
              id="catalog-image"
              value={draft.image}
              placeholder="namespace/image:tag"
              onChange={(e) => set("image", e.target.value)}
            />
          </Field>
          <Field label="Command" htmlFor="catalog-command" hint="One argument per line">
            <Textarea
              id="catalog-command"
              className="h-20 font-mono text-xs"
              value={commandText}
              onChange={(e) => setCommandText(e.target.value)}
            />
          </Field>
          <div className="grid gap-3 md:grid-cols-3">
            <Field label="Transport" htmlFor="catalog-transport">
              <Select
                id="catalog-transport"
                value={draft.transport}
                onChange={(e) => {
                  const transport = e.target.value;
                  // The switch is hidden for http, so clear any earlier value
                  // before submitting (backend rejects http + disable_network).
                  setDraft((prev) => ({
                    ...prev,
                    transport,
                    ...(transport === "http" ? { disable_network: false } : {}),
                  }));
                }}
              >
                <option value="stdio">stdio</option>
                <option value="http">http</option>
              </Select>
            </Field>
            <Field label="Container port" htmlFor="catalog-port">
              <Input
                id="catalog-port"
                type="number"
                value={draft.container_port ?? ""}
                disabled={draft.transport !== "http"}
                onChange={(e) =>
                  set("container_port", e.target.value === "" ? null : Number(e.target.value))
                }
              />
            </Field>
            <Field label="HTTP path" htmlFor="catalog-path">
              <Input
                id="catalog-path"
                value={draft.path}
                onChange={(e) => set("path", e.target.value)}
              />
            </Field>
          </div>
          <div className="grid gap-3 md:grid-cols-2">
            <Field label="Network (optional)" htmlFor="catalog-network">
              <Input
                id="catalog-network"
                value={draft.network ?? ""}
                onChange={(e) => set("network", e.target.value || null)}
              />
            </Field>
            <div className="flex flex-col gap-2">
              <label className="flex items-center justify-between rounded-lg border border-border-default px-3 py-2 text-sm">
                Publish container port
                <Switch
                  checked={draft.publish}
                  onCheckedChange={(checked) => set("publish", checked)}
                  aria-label="Publish container port"
                />
              </label>
              <label className="flex items-center justify-between rounded-lg border border-border-default px-3 py-2 text-sm">
                Persistent data
                <Switch
                  checked={draft.persistent}
                  onCheckedChange={(checked) => set("persistent", checked)}
                  aria-label="Persistent data"
                />
              </label>
              <label className="flex items-center justify-between rounded-lg border border-border-default px-3 py-2 text-sm">
                Disable container network
                <Switch
                  checked={draft.disable_network}
                  disabled={draft.transport === "http"}
                  onCheckedChange={(checked) => set("disable_network", checked)}
                  aria-label="Disable container network"
                />
              </label>
            </div>
          </div>
          <Field label="Data path" htmlFor="catalog-data-path">
            <Input
              id="catalog-data-path"
              value={draft.data_path ?? ""}
              disabled={!draft.persistent}
              onChange={(e) => set("data_path", e.target.value || null)}
            />
          </Field>
        </FormSection>

        <FormSection
          title="Environment variables"
          action={
            <Button
              type="button"
              size="sm"
              variant="secondary"
              onClick={() =>
                set("env", [
                  ...draft.env,
                  { name: "", description: "", required: true, default: null, secret: false },
                ])
              }
            >
              <Plus className="mr-1.5 h-3.5 w-3.5" aria-hidden="true" />
              Add variable
            </Button>
          }
        >
          {draft.env.length === 0 ? (
            <p className="text-xs text-fg-muted">No environment variables declared.</p>
          ) : (
            <div className="flex flex-col gap-2">{draft.env.map(envRow)}</div>
          )}
        </FormSection>

        <FormSection title="Advanced">
          <Field label="Tool annotations (JSON)" htmlFor="catalog-annotations">
            <Textarea
              id="catalog-annotations"
              className="h-28 font-mono text-xs"
              value={annotationsText}
              onChange={(e) => setAnnotationsText(e.target.value)}
            />
          </Field>
          <Field label="HTTP headers (JSON)" htmlFor="catalog-headers">
            <Textarea
              id="catalog-headers"
              className="h-24 font-mono text-xs"
              value={headersText}
              onChange={(e) => setHeadersText(e.target.value)}
            />
          </Field>
        </FormSection>
      </div>
    </Dialog>
  );
}
