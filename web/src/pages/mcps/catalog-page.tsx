import { Alert } from "@ui/ui/Alert";
import { Button } from "@ui/ui/Button";
import { Card, CardBody } from "@ui/ui/Card";
import { ConfirmDialog } from "@ui/ui/ConfirmDialog";
import { Loading } from "@ui/ui/LoadingSpinner";
import { RevisionBadge } from "@ui/ui/StatusBadge";
import { Plus, RefreshCw } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { ApiError } from "../../api/client";
import { errorDetail, isConflict } from "../../api/errors";
import {
  useAdminCatalog,
  useAuthRole,
  useDeleteCatalogEntry,
  useMcpCatalog,
  useMcps,
  useReloadCatalog,
} from "../../api/hooks";
import type { AdminCatalogEntryOut, McpOut } from "../../api/types";
import { RoleNotice } from "../../components/ui/role-notice";
import { useWorkspace } from "../../contexts/workspace-context";
import { CatalogBrowser } from "./catalog-browser";
import { CatalogEntryDialog } from "./catalog-entry-dialog";
import { McpFormDialog } from "./mcp-form-dialog";

/** Catalog keys that already have an MCP in this workspace. */
export function configuredCatalogKeys(mcps: McpOut[] | undefined): Set<string> {
  return new Set(
    (mcps ?? [])
      .map((mcp) => mcp.catalog_key)
      .filter((key): key is string => typeof key === "string" && key !== ""),
  );
}

/** Server-reported MCPs that block a catalog delete (canonical error `blockers`). */
export function catalogBlockers(error: unknown): string[] {
  if (!(error instanceof ApiError)) return [];
  const body = error.body;
  if (!body || typeof body !== "object") return [];
  const blockers = (body as { blockers?: unknown }).blockers;
  return Array.isArray(blockers)
    ? blockers.filter((blocker): blocker is string => typeof blocker === "string")
    : [];
}

function DeleteError({ error, onReload }: { error: unknown; onReload: () => void }) {
  if (isConflict(error)) {
    const blockers = catalogBlockers(error);
    return (
      <Alert variant="warning" role="alert">
        <p className="font-medium">The catalog entry cannot be deleted.</p>
        {blockers.length > 0 ? (
          <>
            <p className="mt-1">These MCPs still use it:</p>
            <ul className="ml-4 mt-1 list-disc">
              {blockers.map((blocker) => (
                <li key={blocker}>{blocker}</li>
              ))}
            </ul>
          </>
        ) : (
          <>
            <p className="mt-1">{errorDetail(error)}</p>
            <Button type="button" size="sm" variant="secondary" className="mt-2" onClick={onReload}>
              <RefreshCw className="h-3.5 w-3.5" />
              Reload catalog
            </Button>
          </>
        )}
      </Alert>
    );
  }
  return (
    <Alert variant="error" role="alert">
      {errorDetail(error)}
    </Alert>
  );
}

function MemberCatalogView({ workspaceId }: { workspaceId: number | undefined }) {
  const catalog = useMcpCatalog(workspaceId);
  const mcps = useMcps(workspaceId ?? 0);
  return (
    <>
      <div className="mb-6">
        <RoleNotice title="Read-only catalog">
          You can browse available MCPs, but adding one to this workspace requires the superadmin
          role. Ask a superadmin if you need an MCP added.
        </RoleNotice>
      </div>
      <CatalogBrowser
        entries={catalog.data}
        loading={catalog.isLoading}
        error={catalog.error}
        onRetry={() => catalog.refetch()}
        configuredKeys={configuredCatalogKeys(mcps.data)}
      />
    </>
  );
}

function AdminCatalogView({ workspaceId }: { workspaceId: number | undefined }) {
  const catalog = useAdminCatalog();
  const mcps = useMcps(workspaceId ?? 0);
  const removeEntry = useDeleteCatalogEntry();
  const reloadCatalog = useReloadCatalog();

  const [entryDialogOpen, setEntryDialogOpen] = useState(false);
  const [editingEntry, setEditingEntry] = useState<AdminCatalogEntryOut | undefined>();
  const [deletingEntry, setDeletingEntry] = useState<AdminCatalogEntryOut | null>(null);
  const [deleteError, setDeleteError] = useState<unknown>(null);
  const [createMcpOpen, setCreateMcpOpen] = useState(false);
  const [presetKey, setPresetKey] = useState<string | undefined>();

  const revision = catalog.data?.revision ?? 0;
  const catalogReady = catalog.data !== undefined;

  const openCreate = () => {
    setEditingEntry(undefined);
    setEntryDialogOpen(true);
  };

  const onReload = () => {
    void catalog.refetch();
  };

  const onDelete = async () => {
    if (!deletingEntry) return;
    setDeleteError(null);
    try {
      await removeEntry.mutateAsync({ key: deletingEntry.key, expectedRevision: revision });
      toast.success(`Catalog entry ${deletingEntry.name} deleted`);
      setDeletingEntry(null);
    } catch (error) {
      setDeleteError(error);
    }
  };

  return (
    <>
      <div className="mb-6 flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2">
          <RevisionBadge revision={revision} label="Catalog revision" />
          {catalog.isFetching ? (
            <span role="status" className="inline-flex items-center">
              <RefreshCw className="h-4 w-4 animate-spin text-fg-muted" aria-hidden="true" />
              <span className="sr-only">Refreshing catalog</span>
            </span>
          ) : null}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Button
            size="sm"
            variant="secondary"
            disabled={!catalogReady}
            loading={reloadCatalog.isPending}
            onClick={async () => {
              try {
                await reloadCatalog.mutateAsync();
                toast.success("Catalog reloaded");
              } catch (error) {
                toast.error(errorDetail(error));
              }
            }}
          >
            <RefreshCw className="h-3.5 w-3.5" />
            Reload
          </Button>
          <Button size="sm" variant="secondary" disabled={!catalogReady} onClick={openCreate}>
            <Plus className="h-3.5 w-3.5" />
            New entry
          </Button>
          <Button
            size="sm"
            onClick={() => {
              setPresetKey(undefined);
              setCreateMcpOpen(true);
            }}
          >
            <Plus className="h-3.5 w-3.5" />
            Add MCP
          </Button>
        </div>
      </div>

      <CatalogBrowser
        entries={catalog.data?.entries}
        loading={catalog.isLoading}
        error={catalog.error}
        onRetry={onReload}
        onSelectPreset={(key) => {
          setPresetKey(key);
          setCreateMcpOpen(true);
        }}
        configuredKeys={configuredCatalogKeys(mcps.data)}
        canManageEntries
        onCreateEntry={openCreate}
        onEditEntry={(entry) => {
          setEditingEntry(entry);
          setEntryDialogOpen(true);
        }}
        onDeleteEntry={(entry) => {
          setDeleteError(null);
          setDeletingEntry(entry);
        }}
      />

      {entryDialogOpen ? (
        <CatalogEntryDialog
          open
          onOpenChange={(open) => {
            setEntryDialogOpen(open);
            if (!open) setEditingEntry(undefined);
          }}
          entry={editingEntry}
          revision={revision}
          onReload={onReload}
        />
      ) : null}

      {createMcpOpen ? (
        <McpFormDialog
          open
          onOpenChange={(open) => {
            setCreateMcpOpen(open);
            if (!open) setPresetKey(undefined);
          }}
          initialCatalogKey={presetKey}
          onSaved={() => {}}
        />
      ) : null}

      <ConfirmDialog
        open={deletingEntry !== null}
        title={
          deletingEntry ? `Delete catalog entry ${deletingEntry.name}?` : "Delete catalog entry?"
        }
        description={
          <>
            The entry is tombstoned: seeded entries stay deleted across restarts and upgrades.
            Workspaces can no longer add it, and MCPs already using it block the delete.
          </>
        }
        confirmLabel="Delete catalog entry"
        loading={removeEntry.isPending}
        error={deleteError ? <DeleteError error={deleteError} onReload={onReload} /> : null}
        onConfirm={onDelete}
        onCancel={() => {
          setDeletingEntry(null);
          setDeleteError(null);
        }}
      />
    </>
  );
}

export function CatalogPage() {
  const { workspace } = useWorkspace();
  const { isAdmin, ready } = useAuthRole();

  if (!ready) {
    return (
      <Card>
        <CardBody className="py-10">
          <Loading label="Checking access..." />
        </CardBody>
      </Card>
    );
  }

  return isAdmin ? (
    <AdminCatalogView workspaceId={workspace?.id} />
  ) : (
    <MemberCatalogView workspaceId={workspace?.id} />
  );
}
