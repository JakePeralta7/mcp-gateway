import { PageLayout } from "@ui/layout/PageLayout";
import { Badge } from "@ui/ui/Badge";
import { Breadcrumbs } from "@ui/ui/Breadcrumbs";
import { Button } from "@ui/ui/Button";
import { Card, CardBody, CardHeader } from "@ui/ui/Card";
import { ConfirmDialog } from "@ui/ui/ConfirmDialog";
import { type Column, DataTable } from "@ui/ui/DataTable";
import { EmptyState } from "@ui/ui/EmptyState";
import { ApiErrorView } from "@ui/ui/ErrorState";
import { Menu, MenuContent, MenuItem, MenuSeparator, MenuTrigger } from "@ui/ui/Menu";
import { StatusBadge } from "@ui/ui/StatusBadge";
import { History, KeyRound, MoreHorizontal, Pencil, Plus, RefreshCw, Trash2 } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { formatApiError, isConflict, isNotFound } from "../../api/errors";
import { useWorkspaces } from "../../api/hooks";
import {
  type SkillSourceIn,
  type SkillSourceOut,
  type SkillSourceRevisionOut,
  type SkillSourceSyncOut,
  type SkillSourceUpdate,
  useApplySkillSourceRevision,
  useCreateSkillSource,
  useDeleteSkillSource,
  useRollbackSkillSource,
  useRotateSkillSourceCredential,
  useSkillSource,
  useSkillSourceRevisions,
  useSkillSources,
  useSyncSkillSource,
  useUpdateSkillSource,
} from "../../api/skills";
import { MobileRecordCard } from "../../components/ui/mobile-record-card";
import { useWorkspace } from "../../contexts/workspace-context";
import { formatDateTime, truncate } from "../../lib/format";
import { SkillSourceFormDialog } from "./skill-source-form-dialog";
import { SkillSourceHistoryDialog } from "./skill-source-history-dialog";
import { SkillSourceRotateDialog } from "./skill-source-rotate-dialog";

function describeError(err: unknown): string {
  const { message, detail } = formatApiError(err);
  return detail ? `${message} ${detail}` : message;
}

function describeDiff(diff: SkillSourceSyncOut["diff"]): string {
  if (!diff) return "";
  const parts: string[] = [];
  if (diff.added?.length) parts.push(`+${diff.added.length} added`);
  if (diff.updated?.length) parts.push(`~${diff.updated.length} updated`);
  if (diff.removed?.length) parts.push(`-${diff.removed.length} removed`);
  return parts.join(" · ");
}

function notifySync(outcome: SkillSourceSyncOut, verb = "Sync"): void {
  if (outcome.status === "failed") {
    toast.error(`${verb} failed`, {
      description: outcome.error ?? outcome.error_category ?? "The source could not be synced.",
    });
    return;
  }
  if (outcome.status === "staged") {
    toast.success("Sync staged for review", {
      description: "Open History, review the diff and manifest, then apply the revision.",
    });
    return;
  }
  if (outcome.status === "unchanged") {
    toast.success("Already up to date", { description: "The resolved commit has not changed." });
    return;
  }
  const diff = describeDiff(outcome.diff);
  toast.success(outcome.status === "applied" ? "Sync applied" : `${verb} finished`, {
    description: diff || "The served catalog is up to date.",
  });
}

function SourceActions({
  source,
  syncing,
  onSync,
  onHistory,
  onEdit,
  onRotate,
  onDelete,
}: {
  source: SkillSourceOut;
  syncing: boolean;
  onSync: () => void;
  onHistory: () => void;
  onEdit: () => void;
  onRotate: () => void;
  onDelete: () => void;
}) {
  return (
    <div className="flex items-center justify-end gap-1">
      <Button
        variant="ghost"
        size="icon"
        aria-label={`Sync ${source.label}`}
        title="Sync now"
        loading={syncing}
        onClick={onSync}
      >
        <RefreshCw className="h-4 w-4" />
      </Button>
      <Button
        variant="ghost"
        size="icon"
        aria-label={`History for ${source.label}`}
        title="Revision history"
        onClick={onHistory}
      >
        <History className="h-4 w-4" />
      </Button>
      <Menu>
        <MenuTrigger asChild>
          <Button variant="ghost" size="icon" aria-label={`Actions for ${source.label}`}>
            <MoreHorizontal className="h-4 w-4" />
          </Button>
        </MenuTrigger>
        <MenuContent align="end">
          <MenuItem onSelect={onEdit}>
            <Pencil className="h-4 w-4" aria-hidden="true" />
            Edit source
          </MenuItem>
          <MenuItem onSelect={onRotate}>
            <KeyRound className="h-4 w-4" aria-hidden="true" />
            Rotate credential
          </MenuItem>
          <MenuSeparator />
          <MenuItem variant="danger" onSelect={onDelete}>
            <Trash2 className="h-4 w-4" aria-hidden="true" />
            Delete source
          </MenuItem>
        </MenuContent>
      </Menu>
    </div>
  );
}

export function SkillSourcesPage() {
  return (
    <PageLayout
      title="Skill sources"
      breadcrumbs={
        <Breadcrumbs items={[{ label: "Skills", to: "/skills" }, { label: "Skill sources" }]} />
      }
      subtitle="Manage git-backed sources that sync SKILL.md bundles into the hosted catalog"
    >
      <SkillSourceManager />
    </PageLayout>
  );
}

function SkillSourceManager() {
  const sources = useSkillSources();
  const workspaces = useWorkspaces();
  const { workspace } = useWorkspace();
  const create = useCreateSkillSource();
  const update = useUpdateSkillSource();
  const remove = useDeleteSkillSource();
  const sync = useSyncSkillSource();
  const rotate = useRotateSkillSourceCredential();
  const applyRevision = useApplySkillSourceRevision();
  const rollbackRevision = useRollbackSkillSource();

  const [editing, setEditing] = useState<SkillSourceOut | "new" | null>(null);
  const [historyId, setHistoryId] = useState<number | null>(null);
  const [deleting, setDeleting] = useState<SkillSourceOut | null>(null);
  const [rotating, setRotating] = useState<SkillSourceOut | null>(null);

  const historySource = useSkillSource(historyId);
  const revisions = useSkillSourceRevisions(historyId);

  const rows = sources.data?.sources ?? [];
  const visibleRows = rows.filter(
    (row) => workspace === null || row.is_global || row.workspace_id === workspace.id,
  );
  const workspaceNames = new Map((workspaces.data ?? []).map((item) => [item.id, item.name]));
  const historyRow = historySource.data ?? rows.find((row) => row.id === historyId) ?? null;
  const defaultWorkspaceId = workspace?.id ?? workspaces.data?.[0]?.id ?? null;

  const refresh = async () => {
    await sources.refetch();
  };

  const createSource = async (body: SkillSourceIn) => {
    try {
      await create.mutateAsync(body);
      toast.success("Source created");
      setEditing(null);
    } catch (err) {
      if (isConflict(err) || isNotFound(err)) {
        await refresh();
        toast.error("Source changed", { description: describeError(err) });
        setEditing(null);
        return;
      }
      throw err;
    }
  };

  const updateSource = async (id: number, body: SkillSourceUpdate) => {
    try {
      await update.mutateAsync({ id, body });
      toast.success("Source updated");
      setEditing(null);
    } catch (err) {
      if (isConflict(err) || isNotFound(err)) {
        await refresh();
        toast.error("Source changed", { description: describeError(err) });
        setEditing(null);
        return;
      }
      throw err;
    }
  };

  const runSync = async (source: SkillSourceOut, apply?: boolean) => {
    try {
      const outcome = await sync.mutateAsync({ id: source.id, apply });
      notifySync(outcome);
      await refresh();
      if (historyId === source.id) await revisions.refetch();
    } catch (err) {
      toast.error("Sync failed", { description: describeError(err) });
      if (isConflict(err)) await refresh();
    }
  };

  const confirmDelete = async () => {
    if (!deleting) return;
    try {
      await remove.mutateAsync({ id: deleting.id });
      toast.success("Source deleted", {
        description: "Its synced skills were detached from the source, not deleted.",
      });
      setDeleting(null);
    } catch (err) {
      toast.error("Could not delete source", { description: describeError(err) });
      if (isConflict(err) || isNotFound(err)) {
        await refresh();
        setDeleting(null);
      }
    }
  };

  const rotateCredential = async (credential: string) => {
    if (!rotating) return;
    await rotate.mutateAsync({ id: rotating.id, credential });
    toast.success("Credential rotated", {
      description: "Only a masked hint is stored in the UI; the token is never shown.",
    });
    setRotating(null);
  };

  const applyStaged = async (revision: SkillSourceRevisionOut) => {
    if (historyId == null) return;
    try {
      const outcome = await applyRevision.mutateAsync({
        id: historyId,
        revisionId: revision.id,
      });
      notifySync(outcome, "Apply");
      await Promise.all([revisions.refetch(), refresh()]);
    } catch (err) {
      toast.error("Could not apply revision", { description: describeError(err) });
      await revisions.refetch();
    }
  };

  const rollbackTo = async (revision: SkillSourceRevisionOut) => {
    if (historyId == null) return;
    try {
      const outcome = await rollbackRevision.mutateAsync({
        id: historyId,
        revisionId: revision.id,
      });
      notifySync(outcome, "Rollback");
      await Promise.all([revisions.refetch(), refresh()]);
    } catch (err) {
      toast.error("Could not roll back", { description: describeError(err) });
      await revisions.refetch();
    }
  };

  const syncFromHistory = async () => {
    if (historyId == null) return;
    const source = historyRow ?? rows.find((row) => row.id === historyId);
    if (!source) return;
    await runSync(source);
    await revisions.refetch();
  };

  const sourceActions = (row: SkillSourceOut) => (
    <SourceActions
      source={row}
      syncing={sync.isPending && sync.variables?.id === row.id}
      onSync={() => void runSync(row)}
      onHistory={() => setHistoryId(row.id)}
      onEdit={() => setEditing(row)}
      onRotate={() => setRotating(row)}
      onDelete={() => setDeleting(row)}
    />
  );

  const columns: Column<SkillSourceOut>[] = [
    {
      id: "source",
      header: "Source",
      sortable: true,
      sortValue: (row) => row.label,
      filterValue: (row) => `${row.label} ${row.repo_url}`,
      cell: (row) => (
        <div className="min-w-0 max-w-96">
          <p className="truncate font-medium text-fg" title={row.label}>
            {row.label}
          </p>
          <p className="truncate text-xs text-fg-muted" title={row.repo_url}>
            {row.repo_url}
          </p>
          <p className="truncate text-xs text-fg-faint">
            {row.source_mode === "pin" ? "Pinned" : "Track"} <code>{row.ref}</code>
            {row.subdir ? <> · {row.subdir}</> : null}
          </p>
        </div>
      ),
    },
    {
      id: "scope",
      header: "Scope",
      sortable: true,
      sortValue: (row) => (row.is_global ? "Global" : "Workspace"),
      cell: (row) => (
        <div className="flex flex-col gap-1">
          <Badge variant={row.is_global ? "info" : "neutral"}>
            {row.is_global ? "Global" : "Workspace"}
          </Badge>
          <span className="text-xs text-fg-muted">
            {workspaceNames.get(row.workspace_id) ?? `#${row.workspace_id}`}
          </span>
        </div>
      ),
    },
    {
      id: "status",
      header: "Status",
      sortable: true,
      sortValue: (row) => row.last_status,
      filterValue: (row) =>
        `${row.last_status}${row.enabled ? "" : " disabled"}${row.failure_count > 0 ? ` ${row.failure_count} failures` : ""}`,
      cell: (row) => (
        <div className="flex flex-col items-start gap-1">
          <StatusBadge status={row.last_status} />
          {!row.enabled ? <Badge variant="neutral">Disabled</Badge> : null}
          {row.failure_count > 0 ? (
            <span className="text-xs text-fg-faint">{row.failure_count} failures</span>
          ) : null}
        </div>
      ),
    },
    {
      id: "next",
      header: "Next sync",
      sortable: true,
      sortValue: (row) => row.next_sync_at ?? "",
      cell: (row) => (
        <div className="text-xs text-fg-muted">
          <p>{formatDateTime(row.next_sync_at)}</p>
          <p className="text-fg-faint">Last {formatDateTime(row.last_synced_at)}</p>
        </div>
      ),
    },
    {
      id: "error",
      header: "Last error",
      cell: (row) =>
        row.last_error ? (
          <span
            className="block max-w-64 break-words text-xs text-danger-700"
            title={row.last_error}
          >
            {truncate(row.last_error, 120)}
          </span>
        ) : (
          <span className="text-xs text-fg-faint">None</span>
        ),
    },
    {
      id: "credential",
      header: "Credential",
      cell: (row) =>
        row.credential_hint ? (
          <code className="font-mono text-xs text-fg-muted">{row.credential_hint}</code>
        ) : (
          <span className="text-xs text-fg-faint">None</span>
        ),
    },
    { id: "actions", header: "", cell: sourceActions },
  ];

  return (
    <Card>
      <CardHeader
        description={
          workspace
            ? `Showing global sources and sources owned by ${workspace.name}. Synced skills appear in the same catalog URL.`
            : "Register an HTTPS git repository and sync its SKILL.md bundles into the hosted catalog."
        }
        actions={
          <Button
            size="sm"
            onClick={() => {
              setEditing("new");
            }}
          >
            <Plus className="mr-1.5 h-3.5 w-3.5" aria-hidden="true" />
            New git source
          </Button>
        }
      />
      <CardBody>
        {sources.isError ? (
          <ApiErrorView
            error={sources.error}
            title="Could not load skill sources"
            onRetry={() => void sources.refetch()}
          />
        ) : (
          <DataTable
            data={visibleRows}
            columns={columns}
            keyExtractor={(row) => row.id}
            loading={sources.isLoading}
            caption="Git-backed skill sources"
            globalSearch
            globalSearchPlaceholder="Search sources…"
            globalSearchLabel="Search skill sources"
            emptyState={
              <EmptyState
                title="No git sources"
                description="Register a repository to sync its skills into the hosted catalog on a schedule."
              />
            }
            renderCard={(row) => (
              <MobileRecordCard
                title={row.label}
                subtitle={<span className="break-all">{row.repo_url}</span>}
                status={<StatusBadge status={row.last_status} />}
                meta={[
                  {
                    label: "Scope",
                    value: row.is_global
                      ? "Global"
                      : (workspaceNames.get(row.workspace_id) ?? `#${row.workspace_id}`),
                  },
                  {
                    label: "Ref",
                    value: `${row.source_mode === "pin" ? "Pinned" : "Track"} ${row.ref}`,
                  },
                  { label: "Next sync", value: formatDateTime(row.next_sync_at) },
                  { label: "Credential", value: row.credential_hint ?? "None" },
                  {
                    label: "Last error",
                    value: row.last_error ? truncate(row.last_error, 120) : "None",
                  },
                ]}
                actions={sourceActions(row)}
              />
            )}
          />
        )}
      </CardBody>

      {editing ? (
        <SkillSourceFormDialog
          source={editing === "new" ? null : editing}
          defaultWorkspaceId={defaultWorkspaceId}
          workspaces={workspaces.data ?? []}
          pending={create.isPending || update.isPending}
          onClose={() => setEditing(null)}
          onCreate={createSource}
          onUpdate={updateSource}
        />
      ) : null}

      {historyId != null ? (
        <SkillSourceHistoryDialog
          source={historyRow}
          revisions={revisions.data?.revisions}
          loading={revisions.isLoading}
          error={revisions.error}
          onRetry={() => void revisions.refetch()}
          syncing={sync.isPending}
          onSync={syncFromHistory}
          applyingId={
            applyRevision.isPending ? (applyRevision.variables?.revisionId ?? null) : null
          }
          rollingBackId={
            rollbackRevision.isPending ? (rollbackRevision.variables?.revisionId ?? null) : null
          }
          onApply={applyStaged}
          onRollback={rollbackTo}
          onClose={() => setHistoryId(null)}
        />
      ) : null}

      {rotating ? (
        <SkillSourceRotateDialog
          source={rotating}
          pending={rotate.isPending}
          onClose={() => setRotating(null)}
          onRotate={rotateCredential}
        />
      ) : null}

      <ConfirmDialog
        open={deleting !== null}
        onOpenChange={(open) => {
          if (!open) setDeleting(null);
        }}
        title={`Delete source ${deleting?.label ?? ""}?`}
        description="Its synced skills are detached from the source and stay in the catalog. Revision history is deleted with the source."
        confirmLabel="Delete source"
        loading={remove.isPending}
        onConfirm={() => void confirmDelete()}
      />
    </Card>
  );
}
