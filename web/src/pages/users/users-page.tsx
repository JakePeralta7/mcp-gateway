import { PageLayout } from "@ui/layout/PageLayout";
import { Badge } from "@ui/ui/Badge";
import { Button } from "@ui/ui/Button";
import type { Column } from "@ui/ui/DataTable";
import { Dialog } from "@ui/ui/Dialog";
import { EmptyState } from "@ui/ui/EmptyState";
import { ApiErrorView } from "@ui/ui/ErrorState";
import { Field, Input, Select } from "@ui/ui/FormField";
import { LoadingSpinner } from "@ui/ui/LoadingSpinner";
import { Switch } from "@ui/ui/Switch";
import { Pencil, Trash2, Users } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { errorDetail } from "../../api/errors";
import { useDeleteUser, useUpdateUser, useUser, useUsers } from "../../api/hooks";
import type { UserOut } from "../../api/types";
import { MobileRecordCard } from "../../components/ui/mobile-record-card";
import { DeleteDialog, ResourceCard } from "../../components/ui/resource";
import { countLabel, formatDateTime } from "../../lib/format";

type StatusFilter = "all" | "enabled" | "disabled";

export function UsersPage() {
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("all");
  const users = useUsers(true, statusFilter === "all" ? undefined : statusFilter === "enabled");
  const deleteUser = useDeleteUser();
  const [editing, setEditing] = useState<UserOut | null>(null);
  const [deleting, setDeleting] = useState<UserOut | null>(null);

  const columns: Column<UserOut>[] = [
    {
      id: "username",
      header: "Username",
      cell: (u) => <span className="font-medium text-fg">{u.username}</span>,
    },
    {
      id: "display_name",
      header: "Display name",
      cell: (u) => <span className="text-fg-muted">{u.display_name ?? "—"}</span>,
    },
    {
      id: "email",
      header: "Email",
      cell: (u) => <span className="text-fg-muted">{u.email ?? "—"}</span>,
    },
    {
      id: "enabled",
      header: "Status",
      filterValue: (u) => (u.enabled ? "enabled" : "disabled"),
      cell: (u) => (
        <Badge variant={u.enabled ? "success" : "danger"}>
          {u.enabled ? "Enabled" : "Disabled"}
        </Badge>
      ),
    },
    {
      id: "workspace_count",
      header: "Workspaces",
      cell: (u) => <span className="text-fg-muted">{u.workspace_count ?? 0}</span>,
    },
    {
      id: "created_at",
      header: "Created",
      cell: (u) => <span className="text-fg-muted">{formatDateTime(u.created_at)}</span>,
    },
    {
      id: "actions",
      header: "Actions",
      className: "text-right",
      cell: (u) => (
        <div className="flex items-center justify-end gap-1">
          <Button
            variant="ghost"
            size="icon"
            title="Edit"
            aria-label={`Edit ${u.username}`}
            onClick={() => setEditing(u)}
          >
            <Pencil className="h-4 w-4" />
          </Button>
          <Button
            variant="ghost"
            size="icon"
            title="Delete"
            aria-label={`Delete ${u.username}`}
            onClick={() => setDeleting(u)}
          >
            <Trash2 className="h-4 w-4 text-danger-500" />
          </Button>
        </div>
      ),
    },
  ];

  const rowActions = (u: UserOut) => (
    <>
      <Button
        variant="ghost"
        size="icon"
        title="Edit"
        aria-label={`Edit ${u.username}`}
        onClick={() => setEditing(u)}
      >
        <Pencil className="h-4 w-4" />
      </Button>
      <Button
        variant="ghost"
        size="icon"
        title="Delete"
        aria-label={`Delete ${u.username}`}
        onClick={() => setDeleting(u)}
      >
        <Trash2 className="h-4 w-4 text-danger-500" />
      </Button>
    </>
  );

  const filtered = statusFilter !== "all";

  return (
    <PageLayout title="Users" subtitle="Manage OIDC-authenticated users and their access">
      <div className="flex flex-col gap-6">
        <ResourceCard
          density="compact"
          caption="Users"
          countLabel={
            users.isError
              ? "—"
              : `${countLabel(users.data?.length ?? 0, "user")} — provisioned automatically on first OIDC login`
          }
          columns={columns}
          data={users.data ?? []}
          keyExtractor={(u) => u.id}
          loading={users.isLoading}
          error={users.error}
          onRetry={() => users.refetch()}
          globalSearch
          globalSearchPlaceholder="Search users…"
          actions={
            <div className="flex items-center gap-2">
              <label htmlFor="users-status-filter" className="text-xs font-medium text-fg-muted">
                Status
              </label>
              <Select
                id="users-status-filter"
                className="h-8 w-auto"
                value={statusFilter}
                onChange={(e) => setStatusFilter(e.target.value as StatusFilter)}
              >
                <option value="all">All</option>
                <option value="enabled">Enabled</option>
                <option value="disabled">Disabled</option>
              </Select>
            </div>
          }
          renderCard={(u) => (
            <MobileRecordCard
              title={u.username}
              subtitle={u.email ?? u.display_name ?? undefined}
              status={
                <Badge variant={u.enabled ? "success" : "danger"}>
                  {u.enabled ? "Enabled" : "Disabled"}
                </Badge>
              }
              meta={[
                { label: "Display name", value: u.display_name ?? "—" },
                { label: "Workspaces", value: u.workspace_count ?? 0 },
                { label: "Created", value: formatDateTime(u.created_at) },
              ]}
              actions={rowActions(u)}
            />
          )}
          emptyState={
            filtered ? (
              <EmptyState
                icon={<Users className="h-8 w-8" />}
                title="No users match this filter"
                description="No users have that account status. Clear the status filter to see everyone."
                action={
                  <Button size="sm" variant="secondary" onClick={() => setStatusFilter("all")}>
                    Clear status filter
                  </Button>
                }
              />
            ) : (
              <EmptyState
                icon={<Users className="h-8 w-8" />}
                title="No users yet"
                description="Users appear here after they log in with OIDC for the first time."
              />
            )
          }
        />

        {editing ? (
          <EditUserDialog
            userId={editing.id}
            onClose={() => setEditing(null)}
            onSaved={() => {
              toast.success("User updated");
              setEditing(null);
            }}
          />
        ) : null}

        <DeleteDialog
          target={deleting}
          onClose={() => setDeleting(null)}
          mutation={deleteUser}
          title={(u) => `Delete ${u.username}?`}
          description="This removes the user, their sessions, and all their workspace memberships. This cannot be undone."
          successMessage="User deleted"
        />
      </div>
    </PageLayout>
  );
}

function EditUserDialog({
  userId,
  onClose,
  onSaved,
}: {
  userId: number;
  onClose: () => void;
  onSaved: () => void;
}) {
  const user = useUser(userId);
  const updateUser = useUpdateUser();
  const [enabled, setEnabled] = useState(user.data?.enabled ?? true);
  const [displayName, setDisplayName] = useState(user.data?.display_name ?? "");
  const [email, setEmail] = useState(user.data?.email ?? "");
  const [initialized, setInitialized] = useState(false);

  if (!initialized && user.data) {
    setEnabled(user.data.enabled);
    setDisplayName(user.data.display_name ?? "");
    setEmail(user.data.email ?? "");
    setInitialized(true);
  }

  if (user.isError) {
    return (
      <Dialog open onOpenChange={(open) => !open && onClose()} title="Edit user">
        <ApiErrorView
          error={user.error}
          title="Could not load user"
          onRetry={() => user.refetch()}
        />
      </Dialog>
    );
  }

  if (user.isLoading) {
    return (
      <Dialog
        open
        onOpenChange={(open) => !open && onClose()}
        title="Edit user"
        description="Loading the user's identity and memberships."
      >
        <LoadingSpinner label="Loading user…" />
      </Dialog>
    );
  }

  if (!user.data) return null;

  return (
    <Dialog
      open
      onOpenChange={(open) => !open && onClose()}
      title={`Edit ${user.data.username}`}
      description="OIDC identity fields are read-only; you can manage access here."
    >
      <form
        className="flex flex-col gap-4"
        onSubmit={async (e) => {
          e.preventDefault();
          try {
            await updateUser.mutateAsync({
              id: userId,
              body: {
                enabled,
                display_name: displayName || null,
                email: email || null,
              },
            });
            onSaved();
          } catch (err) {
            toast.error("Update failed", { description: errorDetail(err) });
          }
        }}
      >
        <div className="rounded-md bg-bg-muted px-3 py-2">
          <p className="text-xs font-medium text-fg-muted">OIDC subject</p>
          <code className="text-xs text-fg">{user.data.oidc_subject}</code>
        </div>

        <Field label="Display name" htmlFor="edit-display-name">
          <Input
            id="edit-display-name"
            value={displayName}
            onChange={(e) => setDisplayName(e.target.value)}
          />
        </Field>
        <Field label="Email" htmlFor="edit-email">
          <Input
            id="edit-email"
            type="email"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
          />
        </Field>
        <div className="flex items-center justify-between rounded-md border border-border-default px-3 py-2">
          <div>
            <p className="text-sm font-medium text-fg">Account enabled</p>
            <p className="text-xs text-fg-muted">
              Disabling revokes all active sessions immediately.
            </p>
          </div>
          <Switch aria-label="Account enabled" checked={enabled} onCheckedChange={setEnabled} />
        </div>

        {user.data.workspaces.length ? (
          <div>
            <p className="text-xs font-medium text-fg-muted">Workspace memberships</p>
            <div className="mt-1 flex flex-wrap gap-1.5">
              {user.data.workspaces.map((m) => (
                <Badge key={m.workspace_id} tone="neutral">
                  {m.workspace_name} · {m.role}
                </Badge>
              ))}
            </div>
          </div>
        ) : null}

        <div className="flex justify-end gap-2">
          <Button type="button" variant="secondary" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" loading={updateUser.isPending}>
            Save
          </Button>
        </div>
      </form>
    </Dialog>
  );
}
