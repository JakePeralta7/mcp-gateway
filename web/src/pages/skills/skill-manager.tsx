import { Badge } from "@ui/ui/Badge";
import { Button } from "@ui/ui/Button";
import { Card, CardBody, CardHeader } from "@ui/ui/Card";
import { ConfirmDialog } from "@ui/ui/ConfirmDialog";
import { CopyButton } from "@ui/ui/CopyButton";
import { type Column, DataTable } from "@ui/ui/DataTable";
import { Dialog } from "@ui/ui/Dialog";
import { EmptyState } from "@ui/ui/EmptyState";
import { ApiErrorView, ConflictPanel } from "@ui/ui/ErrorState";
import { Menu, MenuContent, MenuItem, MenuTrigger } from "@ui/ui/Menu";
import { RevisionBadge, StatusBadge } from "@ui/ui/StatusBadge";
import { strToU8, zipSync } from "fflate";
import {
  Braces,
  ChevronDown,
  Download,
  KeyRound,
  Pencil,
  Plus,
  RefreshCw,
  Trash2,
} from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { errorDetail, isConflict, isNotFound } from "../../api/errors";
import { useWorkspaces } from "../../api/hooks";
import {
  type SkillCatalogEntryIn,
  type SkillCatalogEntryOut,
  type SkillCatalogMutationOut,
  type SkillCatalogOut,
  useCreateSkillCatalogEntry,
  useDeleteSkillCatalogEntry,
  useReloadSkillCatalog,
  useRotateSkillCatalogToken,
  useSkillCatalog,
  useUpdateSkillCatalogEntry,
} from "../../api/skills";
import { MobileRecordCard } from "../../components/ui/mobile-record-card";
import { useWorkspace } from "../../contexts/workspace-context";
import { truncateMiddle } from "../../lib/format";
import { SkillFormDialog } from "./skill-form-dialog";
import { SkillImportDialog } from "./skill-import-dialog";

function downloadSkillZip(entry: SkillCatalogEntryOut): void {
  const files: Record<string, Uint8Array> = {
    [`${entry.name}/SKILL.md`]: strToU8(entry.manifest),
  };
  for (const file of entry.files) {
    files[`${entry.name}/${file.path}`] = strToU8(file.content);
  }
  const blob = new Blob([zipSync(files) as BlobPart], { type: "application/zip" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = `${entry.name}.zip`;
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 0);
}

interface SetupDialogState {
  label: string;
  entry: SkillCatalogEntryOut | null;
  revealed: SkillCatalogMutationOut | null;
}

/** The API returns the catalog URL with a trailing slash; normalize defensively. */
function opencodeConfig(url: string | null | undefined): string {
  const base = url?.replace(/\/+$/, "") || "<catalog_url>";
  return JSON.stringify({ skills: [`${base}/`] }, null, 2);
}

function catalogLabel(workspaceId: number | null, names: Map<number, string>): string {
  if (workspaceId === null) return "Global catalog";
  return `${names.get(workspaceId) ?? `Workspace ${workspaceId}`} catalog`;
}

export function SkillManager() {
  const catalog = useSkillCatalog();
  const workspaces = useWorkspaces();
  const { workspace } = useWorkspace();
  const create = useCreateSkillCatalogEntry();
  const update = useUpdateSkillCatalogEntry();
  const remove = useDeleteSkillCatalogEntry();
  const rotate = useRotateSkillCatalogToken();
  const reload = useReloadSkillCatalog();

  const [editing, setEditing] = useState<SkillCatalogEntryOut | "new" | null>(null);
  const [importing, setImporting] = useState(false);
  const [deleting, setDeleting] = useState<SkillCatalogEntryOut | null>(null);
  const [rotating, setRotating] = useState<SkillCatalogOut | null>(null);
  const [setupDialog, setSetupDialog] = useState<SetupDialogState | null>(null);
  const [conflictNotice, setConflictNotice] = useState<string | null>(null);

  const revision = catalog.data?.revision ?? 0;
  const refreshCatalog = () => catalog.refetch().catch(() => undefined);
  const workspaceNames = new Map((workspaces.data ?? []).map((item) => [item.id, item.name]));
  const selectedWorkspaceId = workspace?.id;
  const entries = (catalog.data?.entries ?? []).filter(
    (entry) =>
      selectedWorkspaceId === undefined ||
      entry.is_global ||
      entry.workspace_id === selectedWorkspaceId,
  );
  const catalogs = (catalog.data?.catalogs ?? []).filter(
    (item) =>
      selectedWorkspaceId === undefined ||
      item.workspace_id === null ||
      item.workspace_id === selectedWorkspaceId,
  );

  const ownerEntry = (entryId: number): SkillCatalogEntryOut | null =>
    entries.find((entry) => entry.id === entryId) ?? null;

  const recoverFromConflict = async () => {
    await catalog.refetch();
    setEditing(null);
    setConflictNotice("Server values loaded; unsaved changes discarded.");
  };

  const save = async (body: SkillCatalogEntryIn) => {
    const isNew = editing === "new";
    const scope = body.is_global ? null : body.workspace_id;
    try {
      if (isNew) {
        const result = await create.mutateAsync({ body, expectedRevision: revision });
        await refreshCatalog();
        setEditing(null);
        setConflictNotice(null);
        setSetupDialog({
          label: catalogLabel(scope, workspaceNames),
          entry: null,
          revealed: result,
        });
        toast.success("Skill created", {
          description: "Copy the catalog URL before leaving this page.",
        });
      } else if (editing && typeof editing !== "string") {
        await update.mutateAsync({ id: editing.id, body, expectedRevision: revision });
        await refreshCatalog();
        setEditing(null);
        setConflictNotice(null);
        toast.success("Skill updated");
      }
    } catch (err) {
      if (isConflict(err) || isNotFound(err)) {
        await recoverFromConflict();
        // The dialog is closed and reseeded; do not surface the raw 409 there.
        return;
      }
      // Validation failures stay in the dialog.
      throw err;
    }
  };

  const importSkill = async (body: SkillCatalogEntryIn) => {
    const scope = body.is_global ? null : body.workspace_id;
    try {
      const result = await create.mutateAsync({ body, expectedRevision: revision });
      await refreshCatalog();
      setImporting(false);
      setConflictNotice(null);
      setSetupDialog({ label: catalogLabel(scope, workspaceNames), entry: null, revealed: result });
      toast.success("Skill imported", {
        description: `${body.files.length + 1} files. Copy the catalog URL before leaving this page.`,
      });
    } catch (err) {
      if (isConflict(err) || isNotFound(err)) {
        await recoverFromConflict();
        setImporting(false);
        return;
      }
      throw err;
    }
  };

  const confirmDelete = async () => {
    if (!deleting) return;
    try {
      await remove.mutateAsync({ id: deleting.id, expectedRevision: revision });
      await refreshCatalog();
      toast.success("Skill deleted");
      setDeleting(null);
    } catch (err) {
      if (isConflict(err) || isNotFound(err)) {
        await recoverFromConflict();
        setDeleting(null);
        return;
      }
      toast.error("Could not delete skill", { description: errorDetail(err) });
    }
  };

  const confirmRotate = async () => {
    if (!rotating) return;
    const label = catalogLabel(rotating.workspace_id, workspaceNames);
    const entry = ownerEntry(rotating.entry_id);
    try {
      const result = await rotate.mutateAsync({
        id: rotating.entry_id,
        expectedRevision: revision,
      });
      await refreshCatalog();
      setRotating(null);
      setConflictNotice(null);
      setSetupDialog({ label, entry, revealed: result });
      toast.success("Catalog token rotated", {
        description: "Update every client config with the new URL.",
      });
    } catch (err) {
      if (isConflict(err) || isNotFound(err)) {
        await recoverFromConflict();
        setRotating(null);
        return;
      }
      toast.error("Could not rotate catalog token", { description: errorDetail(err) });
    }
  };

  const skillActions = (row: SkillCatalogEntryOut) => (
    <div className="flex items-center justify-end gap-1">
      <Button
        variant="ghost"
        size="icon"
        aria-label={`Edit ${row.name}`}
        title="Edit skill"
        onClick={() => {
          setConflictNotice(null);
          setEditing(row);
        }}
      >
        <Pencil className="h-4 w-4" />
      </Button>
      <Button
        variant="ghost"
        size="icon"
        aria-label={`Download ${row.name} as ZIP`}
        title="Download skill ZIP"
        onClick={() => downloadSkillZip(row)}
      >
        <Download className="h-4 w-4" />
      </Button>
      <Button
        variant="ghost"
        size="icon"
        aria-label={`Delete ${row.name}`}
        title="Delete skill"
        onClick={() => setDeleting(row)}
      >
        <Trash2 className="h-4 w-4 text-danger-500" />
      </Button>
    </div>
  );

  const columns: Column<SkillCatalogEntryOut>[] = [
    {
      id: "workspace",
      header: "Workspace",
      sortable: true,
      sortValue: (row) => workspaceNames.get(row.workspace_id) ?? "",
      cell: (row) => (
        <span className="text-fg-muted">
          {workspaceNames.get(row.workspace_id) ?? `#${row.workspace_id}`}
        </span>
      ),
    },
    {
      id: "name",
      header: "Skill",
      sortable: true,
      filterValue: (row) => `${row.name} ${row.description}`,
      cell: (row) => (
        <div className="min-w-0 max-w-80">
          <p className="truncate font-medium text-fg" title={row.name}>
            {row.name}
          </p>
          <p className="truncate text-xs text-fg-muted" title={row.description}>
            {row.description}
          </p>
        </div>
      ),
    },
    {
      id: "global",
      header: "Global",
      sortable: true,
      sortValue: (row) => (row.is_global ? "Global" : "Workspace"),
      cell: (row) => (
        <Badge variant={row.is_global ? "info" : "neutral"}>
          {row.is_global ? "Global" : "Workspace"}
        </Badge>
      ),
    },
    {
      id: "version",
      header: "Version",
      cell: (row) => <code className="text-xs text-fg-muted">{row.version}</code>,
    },
    {
      id: "enabled",
      header: "Status",
      filterValue: (row) => (row.enabled ? "enabled" : "disabled"),
      cell: (row) => <StatusBadge status={row.enabled ? "enabled" : "disabled"} />,
    },
    {
      id: "files",
      header: "Files",
      cell: (row) => <span className="text-fg-muted">{row.files.length + 1}</span>,
    },
    {
      id: "actions",
      header: "",
      cell: skillActions,
    },
  ];

  return (
    <Card>
      <CardHeader
        description={
          workspace
            ? `Showing global skills and skills owned by ${workspace.name}. Adding skills needs no client config change.`
            : "One catalog URL per scope. Adding skills needs no client config change."
        }
        actions={
          <div className="flex flex-wrap items-center justify-end gap-2">
            <RevisionBadge revision={revision} label="Catalog revision" />
            <Button
              size="sm"
              variant="secondary"
              loading={reload.isPending}
              onClick={async () => {
                try {
                  await reload.mutateAsync();
                  await catalog.refetch();
                  toast.success("Skills reloaded");
                } catch (err) {
                  toast.error("Reload failed", { description: errorDetail(err) });
                }
              }}
            >
              <RefreshCw className="mr-1.5 h-3.5 w-3.5" aria-hidden="true" />
              Reload
            </Button>
            <div className="inline-flex">
              <Button
                size="sm"
                className="rounded-r-none"
                onClick={() => {
                  setConflictNotice(null);
                  setEditing("new");
                }}
              >
                <Plus className="mr-1.5 h-3.5 w-3.5" aria-hidden="true" />
                New skill
              </Button>
              <Menu>
                <MenuTrigger asChild>
                  <Button
                    size="sm"
                    className="rounded-l-none border-l-0"
                    aria-label="More skill creation options"
                  >
                    <ChevronDown className="h-3.5 w-3.5" aria-hidden="true" />
                  </Button>
                </MenuTrigger>
                <MenuContent align="end">
                  <MenuItem
                    onSelect={() => {
                      setConflictNotice(null);
                      setEditing("new");
                    }}
                  >
                    Blank skill
                  </MenuItem>
                  <MenuItem
                    onSelect={() => {
                      setConflictNotice(null);
                      setImporting(true);
                    }}
                  >
                    Import skill…
                  </MenuItem>
                </MenuContent>
              </Menu>
            </div>
          </div>
        }
      />
      <CardBody>
        {conflictNotice ? <ConflictPanel>{conflictNotice}</ConflictPanel> : null}
        {catalog.isError ? (
          <ApiErrorView
            error={catalog.error}
            title="Could not load skills"
            onRetry={() => void catalog.refetch()}
          />
        ) : (
          <>
            {catalogs.length > 0 ? (
              <div className="mb-5">
                <p className="mb-2 text-sm font-medium text-fg">Catalogs</p>
                <div className="grid gap-3 md:grid-cols-2">
                  {catalogs.map((item) => {
                    const label = catalogLabel(item.workspace_id, workspaceNames);
                    return (
                      <div
                        key={item.workspace_id ?? "global"}
                        className="min-w-0 overflow-hidden rounded-lg border border-border-default p-4"
                      >
                        <div className="flex items-start justify-between gap-3">
                          <div className="min-w-0">
                            <p className="font-medium text-fg">{label}</p>
                            <p className="text-xs text-fg-muted">
                              {item.enabled_skill_count} of {item.skill_count} skills enabled
                            </p>
                          </div>
                          <Badge variant="neutral">{item.skill_count} skills</Badge>
                        </div>
                        <code
                          className="mt-3 block truncate rounded-lg border border-border-default bg-bg-inset px-3 py-2 text-xs text-fg-muted"
                          title={item.catalog_url_masked}
                        >
                          {item.catalog_url_masked}
                        </code>
                        <div className="mt-3 flex flex-wrap gap-2">
                          <Button
                            size="sm"
                            variant="secondary"
                            onClick={() =>
                              setSetupDialog({
                                label,
                                entry: ownerEntry(item.entry_id),
                                revealed: null,
                              })
                            }
                          >
                            <Braces className="mr-1.5 h-3.5 w-3.5" aria-hidden="true" />
                            Setup instructions
                          </Button>
                          <Button size="sm" variant="secondary" onClick={() => setRotating(item)}>
                            <KeyRound className="mr-1.5 h-3.5 w-3.5" aria-hidden="true" />
                            Rotate token
                          </Button>
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>
            ) : null}
            <DataTable
              data={entries}
              columns={columns}
              keyExtractor={(row) => row.id}
              loading={catalog.isLoading}
              caption="Skills"
              globalSearch
              globalSearchPlaceholder="Search skills…"
              globalSearchLabel="Search skills"
              emptyState={<EmptyState title="No skills" />}
              renderCard={(row) => (
                <MobileRecordCard
                  title={row.name}
                  subtitle={<span className="line-clamp-3">{row.description}</span>}
                  status={<StatusBadge status={row.enabled ? "enabled" : "disabled"} />}
                  meta={[
                    {
                      label: "Workspace",
                      value: workspaceNames.get(row.workspace_id) ?? `#${row.workspace_id}`,
                    },
                    { label: "Scope", value: row.is_global ? "Global" : "Workspace" },
                    { label: "Version", value: truncateMiddle(row.version, 6, 4) },
                    { label: "Files", value: row.files.length + 1 },
                  ]}
                  actions={skillActions(row)}
                />
              )}
            />
          </>
        )}
      </CardBody>

      {editing ? (
        <SkillFormDialog
          entry={editing === "new" ? null : editing}
          defaultWorkspaceId={workspace?.id ?? workspaces.data?.[0]?.id ?? null}
          workspaces={workspaces.data ?? []}
          pending={create.isPending || update.isPending}
          onClose={() => setEditing(null)}
          onSave={save}
        />
      ) : null}

      {importing ? (
        <SkillImportDialog
          defaultWorkspaceId={workspace?.id ?? workspaces.data?.[0]?.id ?? null}
          workspaces={workspaces.data ?? []}
          pending={create.isPending}
          onClose={() => setImporting(false)}
          onImport={importSkill}
        />
      ) : null}

      {setupDialog ? (
        <OpenCodeSetupDialog
          label={setupDialog.label}
          entry={setupDialog.entry}
          revealed={setupDialog.revealed}
          onClose={() => setSetupDialog(null)}
        />
      ) : null}

      <ConfirmDialog
        open={rotating !== null}
        onOpenChange={(open) => {
          if (!open) setRotating(null);
        }}
        title={`Rotate ${rotating ? catalogLabel(rotating.workspace_id, workspaceNames) : "catalog"} token?`}
        description="Every skill in this catalog keeps working. Update every client config with the new URL."
        confirmLabel="Rotate token"
        variant="primary"
        loading={rotate.isPending}
        onConfirm={() => void confirmRotate()}
      />

      <ConfirmDialog
        open={deleting !== null}
        onOpenChange={(open) => {
          if (!open) setDeleting(null);
        }}
        title={`Delete skill ${deleting?.name ?? ""}?`}
        description="The catalog URL keeps working for the remaining skills."
        confirmLabel="Delete skill"
        loading={remove.isPending}
        onConfirm={() => void confirmDelete()}
      />
    </Card>
  );
}

function OpenCodeSetupDialog({
  label,
  entry,
  revealed,
  onClose,
}: {
  label: string;
  entry: SkillCatalogEntryOut | null;
  revealed: SkillCatalogMutationOut | null;
  onClose: () => void;
}) {
  const isRevealed = revealed?.catalog_url != null;
  const url = revealed?.catalog_url ?? entry?.catalog_url_masked ?? "";
  const snippet = opencodeConfig(url);

  return (
    <Dialog
      open
      onOpenChange={(open) => !open && onClose()}
      title="Set up OpenCode"
      maxWidth="max-w-2xl"
      description={
        isRevealed
          ? `The full ${label} URL is shown once. Save it before closing this dialog.`
          : `The ${label} token is masked. Rotate the catalog token to get a usable URL.`
      }
      footer={
        <div className="flex justify-end">
          <Button variant="secondary" onClick={onClose}>
            Done
          </Button>
        </div>
      }
    >
      <div className="flex flex-col gap-5">
        <ol className="flex list-decimal flex-col gap-5 pl-5 text-sm text-fg-muted">
          <li className="pl-1">
            <p className="font-medium text-fg">Copy the catalog URL</p>
            <p className="mt-1">
              This URL includes the opaque path token. It is shown in full on create, import, and
              catalog token rotation.
            </p>
            <div className="mt-2 flex items-center gap-2 rounded-lg border border-border-default bg-bg-inset px-3 py-2">
              <code className="min-w-0 flex-1 break-all font-mono text-xs text-fg">{url}</code>
              {isRevealed ? <CopyButton value={url} label="Catalog URL" /> : null}
            </div>
            {revealed?.catalog_token ? (
              <div className="mt-2 flex items-center gap-2 rounded-lg border border-border-default bg-bg-inset px-3 py-2">
                <code className="min-w-0 flex-1 break-all font-mono text-xs text-fg">
                  {revealed.catalog_token}
                </code>
                <CopyButton value={revealed.catalog_token} label="Catalog token" />
              </div>
            ) : null}
          </li>
          <li className="pl-1">
            <p className="font-medium text-fg">Open your OpenCode config</p>
            <p className="mt-1">
              Use the project file at <code>.opencode/opencode.json</code> or{" "}
              <code>.opencode/opencode.jsonc</code>, or the global file at{" "}
              <code>~/.config/opencode/opencode.json</code> / <code>opencode.jsonc</code>.
            </p>
          </li>
          <li className="pl-1">
            <p className="font-medium text-fg">Add the skills entry</p>
            <p className="mt-1">
              Add this URL once. Keep the trailing slash. Adding or editing skills later needs no
              config change; OpenCode combines <code>skills</code> arrays from every config file it
              discovers.
            </p>
            <div className="mt-2 flex items-start gap-2 rounded-lg border border-border-default bg-bg-inset px-3 py-2">
              <pre className="min-w-0 flex-1 overflow-x-auto whitespace-pre-wrap font-mono text-xs text-fg">
                {snippet}
              </pre>
              {isRevealed ? <CopyButton value={snippet} label="OpenCode config snippet" /> : null}
            </div>
          </li>
          <li className="pl-1">
            <p className="font-medium text-fg">Restart or reload OpenCode</p>
            <p className="mt-1">
              The next discovery fetches <code>index.json</code>, which lists every enabled skill in
              the {label}. Content changes are detected from the version, so no URL change is needed
              for edits.
            </p>
          </li>
          <li className="pl-1">
            <p className="font-medium text-fg">Protect the URL</p>
            <p className="mt-1">
              Treat the URL as a credential and use HTTPS. Rotate the catalog token if it is
              exposed.
            </p>
          </li>
        </ol>
      </div>
    </Dialog>
  );
}
