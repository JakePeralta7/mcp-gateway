import { PageLayout } from "@ui/layout/PageLayout";
import { Badge } from "@ui/ui/Badge";
import { Button } from "@ui/ui/Button";
import { type Column, DataTable } from "@ui/ui/DataTable";
import { Dialog } from "@ui/ui/Dialog";
import { EmptyState } from "@ui/ui/EmptyState";
import { Field, Input, Select } from "@ui/ui/FormField";
import { Plus, Trash2, UsersRound } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import {
  useAddGroupMember,
  useCreateGroup,
  useDeleteGroup,
  useGroupMembers,
  useGroups,
  useRemoveGroupMember,
  useUpdateGroupMember,
  useUsers,
} from "../../api/hooks";
import type { GroupOut } from "../../api/types";
import { AddMemberForm } from "../../components/ui/add-member-form";
import { DeleteDialog, ResourceCard, useAsyncAction } from "../../components/ui/resource";
import { countLabel, errorDetail, formatDateTime } from "../../lib/utils";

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
          <Button variant="ghost" size="icon" title="Delete" onClick={() => setDeleting(g)}>
            <Trash2 className="h-4 w-4 text-danger-500" />
          </Button>
        </div>
      ),
    },
  ];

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

function GroupMembersDialog({ group, onClose }: { group: GroupOut; onClose: () => void }) {
  const members = useGroupMembers(group.id);
  const users = useUsers();
  const addMember = useAddGroupMember();
  const updateMember = useUpdateGroupMember();
  const removeMember = useRemoveGroupMember();

  const availableUsers = (users.data ?? []).filter(
    (u) => !members.data?.some((m) => m.user_id === u.id),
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
                  <Button
                    variant="ghost"
                    size="icon"
                    title="Remove"
                    onClick={async () => {
                      try {
                        await removeMember.mutateAsync({ groupId: group.id, userId: m.user_id });
                        toast.success("Member removed");
                      } catch (err) {
                        toast.error("Failed to remove member", { description: errorDetail(err) });
                      }
                    }}
                  >
                    <Trash2 className="h-4 w-4 text-danger-500" />
                  </Button>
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
        />
      </div>
    </Dialog>
  );
}
