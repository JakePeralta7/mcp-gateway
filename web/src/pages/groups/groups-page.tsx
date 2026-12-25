import { PageLayout } from "@ui/layout/PageLayout";
import { Alert } from "@ui/ui/Alert";
import { Badge } from "@ui/ui/Badge";
import { Button } from "@ui/ui/Button";
import { ConfirmDialog } from "@ui/ui/ConfirmDialog";
import { type Column, DataTable } from "@ui/ui/DataTable";
import { Dialog } from "@ui/ui/Dialog";
import { EmptyState } from "@ui/ui/EmptyState";
import { Field, Input, Select } from "@ui/ui/FormField";
import { Pencil, Plus, Trash2, UsersRound } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { errorDetail, isConflict } from "../../api/errors";
import {
  useAddGroupMember,
  useCreateGroup,
  useDeleteGroup,
  useGroupMembers,
  useGroups,
  useRemoveGroupMember,
  useUpdateGroup,
  useUpdateGroupMember,
  useUsers,
} from "../../api/hooks";
import type { GroupMemberOut, GroupOut } from "../../api/types";
import { AddMemberForm } from "../../components/ui/add-member-form";
import { MobileRecordCard } from "../../components/ui/mobile-record-card";
import { DeleteDialog, ResourceCard, useAsyncAction } from "../../components/ui/resource";
import { countLabel, formatDateTime } from "../../lib/format";

export function GroupsPage() {
  const groups = useGroups();
  const createGroup = useCreateGroup();
  const deleteGroup = useDeleteGroup();
  const { run: create, pending: creating } = useAsyncAction(
    (name: string, description: string) =>
      createGroup.mutateAsync({ name, description: description || null }),
    "Group created",
    "Create failed",
  );
  const [createOpen, setCreateOpen] = useState(false);
  const [editing, setEditing] = useState<GroupOut | null>(null);
  const [managing, setManaging] = useState<GroupOut | null>(null);
  const [deleting, setDeleting] = useState<GroupOut | null>(null);
  const [newName, setNewName] = useState("");
  const [newDescription, setNewDescription] = useState("");

  const columns: Column<GroupOut>[] = [
    {
      id: "name",
      header: "Name",
      cell: (g) => <span className="font-medium text-fg">{g.name}</span>,
    },
    {
      id: "slug",
      header: "Slug",
      cell: (g) => (
        <code className="rounded-md bg-bg-muted px-1.5 py-0.5 text-xs text-fg-muted">{g.slug}</code>
      ),
    },
    {
      id: "description",
      header: "Description",
      cell: (g) => <span className="text-fg-muted">{g.description ?? "—"}</span>,
    },
    {
      id: "created_at",
      header: "Created",
      cell: (g) => <span className="text-fg-muted">{formatDateTime(g.created_at)}</span>,
    },
    {
      id: "actions",
      header: "Actions",
      className: "text-right",
      cell: (g) => (
        <div className="flex items-center justify-end gap-1">
          <Button variant="secondary" size="sm" onClick={() => setManaging(g)}>
            Members
          </Button>
          <Button
            variant="ghost"
            size="icon"
            title="Edit"
            aria-label={`Edit ${g.name}`}
            onClick={() => setEditing(g)}
          >
            <Pencil className="h-4 w-4" />
          </Button>
          <Button
            variant="ghost"
            size="icon"
            title="Delete"
            aria-label={`Delete ${g.name}`}
            onClick={() => setDeleting(g)}
          >
            <Trash2 className="h-4 w-4 text-danger-500" />
          </Button>
        </div>
      ),
    },
  ];

  const rowActions = (g: GroupOut) => (
    <>
      <Button variant="secondary" size="sm" onClick={() => setManaging(g)}>
        Members
      </Button>
      <Button
        variant="ghost"
        size="icon"
        title="Edit"
        aria-label={`Edit ${g.name}`}
        onClick={() => setEditing(g)}
      >
        <Pencil className="h-4 w-4" />
      </Button>
      <Button
        variant="ghost"
        size="icon"
        title="Delete"
        aria-label={`Delete ${g.name}`}
        onClick={() => setDeleting(g)}
      >
        <Trash2 className="h-4 w-4 text-danger-500" />
      </Button>
    </>
  );

  return (
    <PageLayout
      title="Groups"
      subtitle="Teams of users — share workspaces with an entire group at once"
      actions={
        <Button onClick={() => setCreateOpen(true)}>
          <Plus className="h-4 w-4" />
          Create group
        </Button>
      }
    >
      <div className="flex flex-col gap-6">
        <ResourceCard
          density="compact"
          caption="Groups"
          countLabel={groups.isError ? "—" : countLabel(groups.data?.length ?? 0, "group")}
          columns={columns}
          data={groups.data ?? []}
          keyExtractor={(g) => g.id}
          loading={groups.isLoading}
          error={groups.error}
          onRetry={() => groups.refetch()}
          globalSearch
          globalSearchPlaceholder="Search groups…"
          renderCard={(g) => (
            <MobileRecordCard
              title={g.name}
              subtitle={<code className="text-xs">{g.slug}</code>}
              meta={[
                { label: "Description", value: g.description ?? "—" },
                { label: "Created", value: formatDateTime(g.created_at) },
              ]}
              actions={rowActions(g)}
            />
          )}
          emptyState={
            <EmptyState
              icon={<UsersRound className="h-8 w-8" />}
              title="No groups yet"
              description="Create a group to share workspaces with multiple users at once."
              action={
                <Button size="sm" onClick={() => setCreateOpen(true)}>
                  Create group
                </Button>
              }
            />
          }
        />

        {createOpen ? (
          <Dialog
            open
            onOpenChange={setCreateOpen}
            title="Create group"
            description="Groups are globally unique."
          >
            <form
              className="flex flex-col gap-4"
              onSubmit={async (e) => {
                e.preventDefault();
                if (await create(newName, newDescription)) {
                  setNewName("");
                  setNewDescription("");
                  setCreateOpen(false);
                }
              }}
            >
              <Field label="Name" htmlFor="group-name">
                <Input
                  id="group-name"
                  value={newName}
                  onChange={(e) => setNewName(e.target.value)}
                  placeholder="e.g. engineering"
                  required
                />
              </Field>
              <Field label="Description" htmlFor="group-description">
                <Input
                  id="group-description"
                  value={newDescription}
                  onChange={(e) => setNewDescription(e.target.value)}
                  placeholder="Optional"
                />
              </Field>
              <div className="flex justify-end gap-2">
                <Button type="button" variant="secondary" onClick={() => setCreateOpen(false)}>
                  Cancel
                </Button>
                <Button type="submit" loading={creating} disabled={!newName.trim()}>
                  Create
                </Button>
              </div>
            </form>
          </Dialog>
        ) : null}

        {editing ? <GroupEditDialog group={editing} onClose={() => setEditing(null)} /> : null}

        {managing ? (
          <GroupMembersDialog group={managing} onClose={() => setManaging(null)} />
        ) : null}

        <DeleteDialog
          target={deleting}
          onClose={() => setDeleting(null)}
          mutation={deleteGroup}
          title={(g) => `Delete ${g.name}?`}
          description="This removes the group and revokes workspace access for all its members. Individual user memberships are not affected."
          successMessage="Group deleted"
        />
      </div>
    </PageLayout>
  );
}

function GroupEditDialog({ group, onClose }: { group: GroupOut; onClose: () => void }) {
  const updateGroup = useUpdateGroup();
  const [name, setName] = useState(group.name);
  const [description, setDescription] = useState(group.description ?? "");
  const [error, setError] = useState<unknown>(null);

  return (
    <Dialog
      open
      onOpenChange={(open) => !open && onClose()}
      title={`Edit ${group.name}`}
      description="Rename the group or update its description. Members and workspace shares are kept; the slug stays unchanged."
    >
      <form
        className="flex flex-col gap-4"
        onSubmit={async (e) => {
          e.preventDefault();
          setError(null);
          try {
            await updateGroup.mutateAsync({
              id: group.id,
              body: { name: name.trim(), description: description || null },
            });
            toast.success("Group updated");
            onClose();
          } catch (err) {
            setError(err);
          }
        }}
      >
        {error ? (
          <Alert variant="error" role="alert">
            <p className="font-medium">
              {isConflict(error) ? "That group name is already in use" : "Could not save group"}
            </p>
            <p>{errorDetail(error)}</p>
          </Alert>
        ) : null}
        <Field label="Name" htmlFor="edit-group-name">
          <Input
            id="edit-group-name"
            value={name}
            onChange={(e) => setName(e.target.value)}
            required
          />
        </Field>
        <Field label="Description" htmlFor="edit-group-description">
          <Input
            id="edit-group-description"
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            placeholder="Optional"
          />
        </Field>
        <div className="flex justify-end gap-2">
          <Button type="button" variant="secondary" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" loading={updateGroup.isPending} disabled={!name.trim()}>
            Save changes
          </Button>
        </div>
      </form>
    </Dialog>
  );
}

function GroupMembersDialog({ group, onClose }: { group: GroupOut; onClose: () => void }) {
  const members = useGroupMembers(group.id);
  const users = useUsers();
  const addMember = useAddGroupMember();
  const updateMember = useUpdateGroupMember();
  const removeMember = useRemoveGroupMember();
  const [removing, setRemoving] = useState<GroupMemberOut | null>(null);

  const availableUsers = (users.data ?? []).filter(
    (u) => !members.data?.some((m) => m.user_id === u.id),
  );

  const roleControl = (m: GroupMemberOut) => (
    <Select
      aria-label={`Role for ${m.username}`}
      className="h-7 w-auto px-2 text-xs"
      value={m.role}
      onChange={async (e) => {
        try {
          await updateMember.mutateAsync({
            groupId: group.id,
            userId: m.user_id,
            body: { role: e.target.value as "owner" | "member" },
          });
          toast.success("Role updated");
        } catch (err) {
          toast.error("Failed to update role", { description: errorDetail(err) });
        }
      }}
    >
      <option value="member">member</option>
      <option value="owner">owner</option>
    </Select>
  );

  const removeControl = (m: GroupMemberOut) => (
    <Button
      variant="ghost"
      size="icon"
      title="Remove"
      aria-label={`Remove ${m.username} from ${group.name}`}
      onClick={() => setRemoving(m)}
    >
      <Trash2 className="h-4 w-4 text-danger-500" />
    </Button>
  );

  return (
    <Dialog
      open
      onOpenChange={(open) => !open && onClose()}
      title={`${group.name} members`}
      description={countLabel(members.data?.length ?? 0, "member")}
      maxWidth="max-w-2xl"
    >
      <div className="flex flex-col gap-4">
        <AddMemberForm<"owner" | "member">
          idPrefix="member"
          members={availableUsers.map((u) => ({ id: u.id, label: u.username }))}
          roles={[{ value: "member" }, { value: "owner" }]}
          defaultRole="member"
          pending={addMember.isPending}
          loadError={users.isError ? users.error : undefined}
          onRetry={() => users.refetch()}
          onSubmit={async ({ memberId, role }) => {
            try {
              await addMember.mutateAsync({
                groupId: group.id,
                body: { user_id: memberId, role },
              });
              toast.success("Member added");
              return true;
            } catch (err) {
              toast.error("Failed to add member", { description: errorDetail(err) });
              return false;
            }
          }}
        />

        <DataTable
          columns={[
            {
              id: "username",
              header: "User",
              cell: (m) => <span className="font-medium text-fg">{m.username}</span>,
            },
            {
              id: "email",
              header: "Email",
              cell: (m) => <span className="text-fg-muted">{m.email ?? "—"}</span>,
            },
            {
              id: "role",
              header: "Role",
              cell: (m) => (
                <Badge variant={m.role === "owner" ? "success" : "neutral"}>{m.role}</Badge>
              ),
            },
            {
              id: "actions",
              header: "",
              className: "text-right",
              cell: (m) => (
                <div className="flex items-center justify-end gap-1">
                  {roleControl(m)}
                  {removeControl(m)}
                </div>
              ),
            },
          ]}
          data={members.data ?? []}
          keyExtractor={(m) => m.user_id}
          loading={members.isLoading}
          error={members.error}
          onRetry={() => members.refetch()}
          density="compact"
          containerClassName="max-h-80 overflow-y-auto"
          caption={`${group.name} members`}
          emptyState={
            <EmptyState title="No members" description="Add users to this group above." />
          }
          renderCard={(m) => (
            <MobileRecordCard
              title={m.username}
              subtitle={m.email ?? undefined}
              status={<Badge variant={m.role === "owner" ? "success" : "neutral"}>{m.role}</Badge>}
              actions={
                <>
                  {roleControl(m)}
                  {removeControl(m)}
                </>
              }
            />
          )}
        />

        {removing ? (
          <ConfirmDialog
            open
            onOpenChange={(open) => !open && setRemoving(null)}
            title={`Remove ${removing.username} from ${group.name}?`}
            description={`${removing.username} loses the access this group grants (role: ${removing.role}). Their individual workspace memberships are not affected. This does not delete their account.`}
            confirmLabel={`Remove ${removing.username}`}
            loading={removeMember.isPending}
            onConfirm={async () => {
              try {
                await removeMember.mutateAsync({ groupId: group.id, userId: removing.user_id });
                toast.success("Member removed");
                setRemoving(null);
              } catch (err) {
                toast.error("Failed to remove member", { description: errorDetail(err) });
              }
            }}
          />
        ) : null}
      </div>
    </Dialog>
  );
}
