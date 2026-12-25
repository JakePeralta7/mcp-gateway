import { PageLayout } from "@ui/layout/PageLayout";
import { Button } from "@ui/ui/Button";
import type { Column } from "@ui/ui/DataTable";
import { EmptyState } from "@ui/ui/EmptyState";
import { Layers, Pencil, Plus, Trash2, Users } from "lucide-react";
import { useState } from "react";
import { useDeleteWorkspace, useMe, useWorkspacesForCurrentUser } from "../../api/hooks";
import type { WorkspaceOut } from "../../api/types";
import { MobileRecordCard } from "../../components/ui/mobile-record-card";
import { DeleteDialog, ResourceCard } from "../../components/ui/resource";
import { useWorkspace } from "../../contexts/workspace-context";
import { countLabel, formatDateTime } from "../../lib/format";
import { WorkspaceFormDialog } from "./workspace-form-dialog";
import { WorkspaceSharingDialog } from "./workspace-sharing-dialog";

export function WorkspacesPage() {
  const { workspace: current } = useWorkspace();
  const me = useMe();
  const isAdmin = me.data?.role === "admin";
  const workspaces = useWorkspacesForCurrentUser();
  const deleteWorkspace = useDeleteWorkspace();

  const canManageAccess = (workspaceId: number): boolean => {
    if (isAdmin) return true;
    const membership = me.data?.workspaces?.find((w) => w.workspace_id === workspaceId);
    return membership?.role === "admin" || membership?.role === "owner";
  };

  const [createOpen, setCreateOpen] = useState(false);
  const [editing, setEditing] = useState<WorkspaceOut | null>(null);
  const [deleting, setDeleting] = useState<WorkspaceOut | null>(null);
  const [sharing, setSharing] = useState<WorkspaceOut | null>(null);

  const rowActions = (w: WorkspaceOut) => (
    <>
      {canManageAccess(w.id) ? (
        <Button
          variant="ghost"
          size="icon"
          title="Manage access"
          aria-label={`Manage access for ${w.name}`}
          onClick={() => setSharing(w)}
        >
          <Users className="h-4 w-4" />
        </Button>
      ) : null}
      {isAdmin ? (
        <>
          <Button
            variant="ghost"
            size="icon"
            title="Edit"
            aria-label={`Edit ${w.name}`}
            onClick={() => setEditing(w)}
          >
            <Pencil className="h-4 w-4" />
          </Button>
          <Button
            variant="ghost"
            size="icon"
            title="Delete"
            aria-label={`Delete ${w.name}`}
            onClick={() => setDeleting(w)}
          >
            <Trash2 className="h-4 w-4 text-danger-500" />
          </Button>
        </>
      ) : null}
    </>
  );

  const columns: Column<WorkspaceOut>[] = [
    {
      id: "name",
      header: "Name",
      cell: (w) => (
        <div className="flex items-center gap-2">
          <p className="font-medium text-fg">{w.name}</p>
          {current?.id === w.id ? (
            <span className="rounded-md bg-accent-50 px-1.5 py-0.5 text-xs font-medium text-accent-700">
              current
            </span>
          ) : null}
        </div>
      ),
    },
    {
      id: "slug",
      header: "Slug",
      cell: (w) => (
        <code className="rounded-md bg-bg-muted px-1.5 py-0.5 text-xs text-fg-muted">{w.slug}</code>
      ),
    },
    {
      id: "description",
      header: "Description",
      cell: (w) => <span className="text-fg-muted">{w.description ?? "—"}</span>,
    },
    {
      id: "created_at",
      header: "Created",
      cell: (w) => <span className="text-fg-muted">{formatDateTime(w.created_at)}</span>,
    },
    {
      id: "actions",
      header: "Actions",
      className: "text-right",
      cell: (w) => <div className="flex items-center justify-end gap-1">{rowActions(w)}</div>,
    },
  ];

  return (
    <PageLayout
      title="Workspaces"
      subtitle="Isolated groups of MCP servers, roles, and agents"
      actions={
        me.data ? (
          <Button onClick={() => setCreateOpen(true)}>
            <Plus className="h-4 w-4" />
            Create workspace
          </Button>
        ) : undefined
      }
    >
      <div className="flex flex-col gap-6">
        <ResourceCard
          density="compact"
          caption="Workspaces"
          countLabel={
            workspaces.isError ? "—" : countLabel(workspaces.data?.length ?? 0, "workspace")
          }
          columns={columns}
          data={workspaces.data ?? []}
          keyExtractor={(w) => w.id}
          loading={workspaces.isLoading}
          error={workspaces.error}
          onRetry={() => workspaces.refetch()}
          globalSearch
          globalSearchPlaceholder="Search workspaces…"
          renderCard={(w) => (
            <MobileRecordCard
              title={w.name}
              subtitle={
                <span className="inline-flex items-center gap-2">
                  <code className="text-xs">{w.slug}</code>
                  {current?.id === w.id ? (
                    <span className="rounded-md bg-accent-50 px-1.5 py-0.5 text-xs font-medium text-accent-700">
                      current
                    </span>
                  ) : null}
                </span>
              }
              meta={[
                { label: "Description", value: w.description ?? "—" },
                { label: "Created", value: formatDateTime(w.created_at) },
              ]}
              actions={rowActions(w)}
            />
          )}
          emptyState={
            <EmptyState
              icon={<Layers className="h-8 w-8" />}
              title="No workspaces yet"
              description="Create a workspace to organize MCP servers, roles, and agents."
              action={
                me.data ? (
                  <Button size="sm" onClick={() => setCreateOpen(true)}>
                    Create workspace
                  </Button>
                ) : undefined
              }
            />
          }
        />

        {me.data ? <WorkspaceFormDialog open={createOpen} onOpenChange={setCreateOpen} /> : null}

        {isAdmin && editing ? (
          <WorkspaceFormDialog
            open
            onOpenChange={(open) => !open && setEditing(null)}
            workspace={editing}
          />
        ) : null}

        {sharing ? (
          <WorkspaceSharingDialog workspace={sharing} onClose={() => setSharing(null)} />
        ) : null}

        <DeleteDialog
          target={isAdmin ? deleting : null}
          onClose={() => setDeleting(null)}
          mutation={deleteWorkspace}
          title={(w) => `Delete ${w.name}?`}
          description={(w) =>
            `All MCP servers, roles, and agents in "${w.name}" will be permanently removed, along with their containers and persistent data volumes.`
          }
          successMessage="Workspace deleted"
        />
      </div>
    </PageLayout>
  );
}
