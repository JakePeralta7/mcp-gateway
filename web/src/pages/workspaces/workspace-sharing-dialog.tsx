import { Trash2, Users, UsersRound } from "lucide-react";
import { useState } from "react";
import {
  useAddWorkspaceMember,
  useInvitableGroups,
  useInvitableUsers,
  useRemoveWorkspaceMember,
  useShareWorkspaceGroup,
  useUnshareWorkspaceGroup,
  useUpdateWorkspaceMemberRole,
  useWorkspaceGroups,
  useWorkspaceMembers,
  useWorkspaceRole,
} from "../../api/hooks";
import type { WorkspaceMemberOut, WorkspaceOut } from "../../api/types";
import { Badge } from "@ui";
import { Button } from "@ui";
import { Dialog } from "@ui";
import { EmptyState } from "@ui";
import { ApiErrorView } from "@ui";
import { Field, Select } from "@ui";
import { DataTable, type Column } from "@ui";
import { useToast } from "../../components/ui/toast";
import { errorDetail } from "../../lib/utils";

type Tab = "members" | "groups";

export function WorkspaceSharingDialog({
  workspace,
  onClose,
}: {
  workspace: WorkspaceOut;
  onClose: () => void;
}) {
  const [tab, setTab] = useState<Tab>("members");

  return (
    <Dialog
      open
      onOpenChange={(open) => !open && onClose()}
      title={`Access to ${workspace.name}`}
      description="Manage who can use this workspace and what they can do."
      maxWidth="max-w-3xl"
    >
      <div className="flex flex-col gap-4">
        <div className="flex gap-1 border-b border-border-default">
          <button
            className={`px-3 py-1.5 text-sm font-medium transition-colors ${
              tab === "members"
                ? "border-b-2 border-accent-600 text-accent-700"
                : "text-fg-muted hover:text-fg"
            }`}
            onClick={() => setTab("members")}
          >
            Members
          </button>
          <button
            className={`px-3 py-1.5 text-sm font-medium transition-colors ${
              tab === "groups"
                ? "border-b-2 border-accent-600 text-accent-700"
                : "text-fg-muted hover:text-fg"
            }`}
            onClick={() => setTab("groups")}
          >
            Groups
          </button>
        </div>
        {tab === "members" ? <MembersTab workspace={workspace} /> : <GroupsTab workspace={workspace} />}
      </div>
    </Dialog>
  );
}

function MembersTab({ workspace }: { workspace: WorkspaceOut }) {
  const { toast } = useToast();
  const members = useWorkspaceMembers(workspace.id);
  const users = useInvitableUsers(workspace.id);
  const { isAdmin, role: myRole } = useWorkspaceRole(workspace.id);
  const canGrantOwner = isAdmin || myRole === "owner";
  const addMember = useAddWorkspaceMember();
  const updateRole = useUpdateWorkspaceMemberRole();
  const removeMember = useRemoveWorkspaceMember();
  const [selectedUser, setSelectedUser] = useState("");
  const [selectedRole, setSelectedRole] = useState<"owner" | "admin" | "member">("member");

  const availableUsers = (users.data ?? []).filter(
    (u) => !members.data?.some((m) => m.user_id === u.id),
  );

  const columns: Column<WorkspaceMemberOut>[] = [
    {
      id: "username",
      header: "User",
      cell: (m) => (
        <div className="flex flex-wrap items-center gap-2">
          <span className="font-medium text-fg">{m.username}</span>
          {m.source_group_id ? (
            <Badge variant="neutral" title="Managed through group sharing">
              via {m.source_group_name ?? `group #${m.source_group_id}`}
            </Badge>
          ) : null}
        </div>
      ),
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
        <Badge variant={m.role === "owner" ? "success" : m.role === "admin" ? "warning" : "neutral"}>
          {m.role}
        </Badge>
      ),
    },
    {
      id: "actions",
      header: "",
      className: "text-right",
      cell: (m) => (
        <div className="flex items-center justify-end gap-1">
          {m.source_group_id ? (
            <span className="text-xs text-fg-subtle">Managed by group</span>
          ) : null}
          {!m.source_group_id ? (
            <>
              <Select
                aria-label={`Role for ${m.username}`}
                className="h-7 w-auto px-2 text-xs"
                value={m.role}
                onChange={async (e) => {
                  try {
                    await updateRole.mutateAsync({
                      workspaceId: workspace.id,
                      userId: m.user_id,
                      body: { role: e.target.value as "owner" | "admin" | "member" },
                    });
                    toast("success", "Role updated");
                  } catch (err) {
                    toast("error", "Failed to update role", errorDetail(err));
                  }
                }}
              >
                <option value="member">member</option>
                <option value="admin">admin</option>
                {canGrantOwner || m.role === "owner" ? (
                  <option value="owner" disabled={!canGrantOwner}>
                    owner
                  </option>
                ) : null}
              </Select>
              <Button
                variant="ghost"
                size="icon"
                title="Remove member"
                onClick={async () => {
                  try {
                    await removeMember.mutateAsync({ workspaceId: workspace.id, userId: m.user_id });
                    toast("success", "Member removed");
                  } catch (err) {
                    toast("error", "Failed to remove member", errorDetail(err));
                  }
                }}
              >
                <Trash2 className="h-4 w-4 text-danger-500" />
              </Button>
            </>
          ) : null}
        </div>
      ),
    },
  ];

  return (
    <div className="flex flex-col gap-4">
      <form
        className="flex items-end gap-2"
        onSubmit={async (e) => {
          e.preventDefault();
          if (!selectedUser) return;
          try {
            await addMember.mutateAsync({
              workspaceId: workspace.id,
              body: { user_id: Number(selectedUser), role: selectedRole },
            });
            toast("success", "Member added");
            setSelectedUser("");
          } catch (err) {
            toast("error", "Failed to add member", errorDetail(err));
          }
        }}
      >
        {users.isError ? (
          <div className="flex-1">
            <ApiErrorView
              error={users.error}
              title="Could not load users"
              onRetry={() => users.refetch()}
            />
          </div>
        ) : (
          <Field label="Add user" htmlFor="ws-member-user" className="flex-1">
            <Select
              id="ws-member-user"
              value={selectedUser}
              onChange={(e) => setSelectedUser(e.target.value)}
            >
              <option value="">Select a user…</option>
              {availableUsers.map((u) => (
                <option key={u.id} value={u.id}>
                  {u.username}
                </option>
              ))}
            </Select>
          </Field>
        )}
        <Field label="Role" htmlFor="ws-member-role">
          <Select
            id="ws-member-role"
            className="h-9"
            value={selectedRole}
            onChange={(e) => setSelectedRole(e.target.value as "owner" | "admin" | "member")}
          >
            <option value="member">member</option>
            <option value="admin">admin</option>
            {canGrantOwner ? <option value="owner">owner</option> : null}
          </Select>
        </Field>
        <Button type="submit" loading={addMember.isPending} disabled={!selectedUser}>
          Add
        </Button>
      </form>

      <DataTable
        columns={columns}
        data={members.data ?? []}
        keyExtractor={(m) => m.user_id}
        loading={members.isLoading}
        error={members.error}
        onRetry={() => members.refetch()}
        caption={`Members of ${workspace.name}`}
        emptyState={
          <EmptyState
            icon={<Users className="h-8 w-8" />}
            title="No members"
            description="Add users to grant them access to this workspace."
          />
        }
      />
    </div>
  );
}

function GroupsTab({ workspace }: { workspace: WorkspaceOut }) {
  const { toast } = useToast();
  const groups = useInvitableGroups(workspace.id);
  const shared = useWorkspaceGroups(workspace.id);
  const { isAdmin, role: myRole } = useWorkspaceRole(workspace.id);
  const canGrantOwner = isAdmin || myRole === "owner";
  const share = useShareWorkspaceGroup();
  const unshare = useUnshareWorkspaceGroup();
  const [selectedGroup, setSelectedGroup] = useState("");
  const [selectedRole, setSelectedRole] = useState<"owner" | "admin" | "member">("member");

  const availableGroups = (groups.data ?? []).filter(
    (g) => !shared.data?.some((s) => s.id === g.id),
  );

  return (
    <div className="flex flex-col gap-4">
      <form
        className="flex items-end gap-2"
        onSubmit={async (e) => {
          e.preventDefault();
          if (!selectedGroup) return;
          try {
            await share.mutateAsync({
              workspaceId: workspace.id,
              body: { group_id: Number(selectedGroup), role: selectedRole },
            });
            toast("success", "Group shared");
            setSelectedGroup("");
          } catch (err) {
            toast("error", "Failed to share group", errorDetail(err));
          }
        }}
      >
        {groups.isError ? (
          <div className="flex-1">
            <ApiErrorView
              error={groups.error}
              title="Could not load groups"
              onRetry={() => groups.refetch()}
            />
          </div>
        ) : (
          <Field label="Share with group" htmlFor="ws-share-group" className="flex-1">
            <Select
              id="ws-share-group"
              value={selectedGroup}
              onChange={(e) => setSelectedGroup(e.target.value)}
            >
              <option value="">Select a group…</option>
              {availableGroups.map((g) => (
                <option key={g.id} value={g.id}>
                  {g.name}
                </option>
              ))}
            </Select>
          </Field>
        )}
        <Field label="Role" htmlFor="ws-share-role">
          <Select
            id="ws-share-role"
            className="h-9"
            value={selectedRole}
            onChange={(e) => setSelectedRole(e.target.value as "owner" | "admin" | "member")}
          >
            <option value="member">member</option>
            <option value="admin">admin</option>
            {canGrantOwner ? <option value="owner">owner</option> : null}
          </Select>
        </Field>
        <Button type="submit" loading={share.isPending} disabled={!selectedGroup}>
          Share
        </Button>
      </form>

      <DataTable
        columns={[
          {
            id: "name",
            header: "Group",
            cell: (g) => <span className="font-medium text-fg">{g.name}</span>,
          },
          {
            id: "slug",
            header: "Slug",
            cell: (g) => <code className="text-xs text-fg-muted">{g.slug}</code>,
          },
          {
            id: "actions",
            header: "",
            className: "text-right",
            cell: (g) => (
              <Button
                variant="ghost"
                size="icon"
                title="Stop sharing"
                onClick={async () => {
                  try {
                    await unshare.mutateAsync({ workspaceId: workspace.id, groupId: g.id });
                    toast("success", "Group unshared");
                  } catch (err) {
                    toast("error", "Failed to unshare group", errorDetail(err));
                  }
                }}
              >
                <Trash2 className="h-4 w-4 text-danger-500" />
              </Button>
            ),
          },
        ]}
        data={shared.data ?? []}
        keyExtractor={(g) => g.id}
        loading={shared.isLoading}
        error={shared.error}
        onRetry={() => shared.refetch()}
        caption={`Groups shared with ${workspace.name}`}
        emptyState={
          <EmptyState
            icon={<UsersRound className="h-8 w-8" />}
            title="No groups shared"
            description="Share this workspace with a group to grant access to all its members."
          />
        }
      />
    </div>
  );
}
