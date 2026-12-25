import { Alert } from "@ui/ui/Alert";
import { Badge } from "@ui/ui/Badge";
import { Button } from "@ui/ui/Button";
import { Combobox } from "@ui/ui/Combobox";
import { ConfirmDialog } from "@ui/ui/ConfirmDialog";
import { type Column, DataTable } from "@ui/ui/DataTable";
import { Dialog } from "@ui/ui/Dialog";
import { EmptyState } from "@ui/ui/EmptyState";
import { ApiErrorView } from "@ui/ui/ErrorState";
import { Field, Select } from "@ui/ui/FormField";
import { TabItem, TabList, TabPanel, Tabs } from "@ui/ui/Tabs";
import { Trash2, Users, UsersRound } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { errorDetail } from "../../api/errors";
import {
  useAddWorkspaceMember,
  useInvitableGroups,
  useInvitableUsers,
  useRemoveWorkspaceMember,
  useShareWorkspaceGroup,
  useTransferOwnership,
  useUnshareWorkspaceGroup,
  useUpdateWorkspaceMemberRole,
  useWorkspaceGroups,
  useWorkspaceMembers,
  useWorkspaceRole,
} from "../../api/hooks";
import { useMe } from "../../api/me";
import type { WorkspaceMemberOut, WorkspaceOut } from "../../api/types";
import { AddMemberForm } from "../../components/ui/add-member-form";
import { MobileRecordCard } from "../../components/ui/mobile-record-card";

type Tab = "members" | "groups";
type WorkspaceRole = "owner" | "admin" | "member";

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
        <Tabs activeTab={tab} onChange={(id) => setTab(id as Tab)}>
          <TabList label="Workspace access">
            <TabItem id="members">Members</TabItem>
            <TabItem id="groups">Groups</TabItem>
          </TabList>
          <TabPanel id="members" keepMounted={false}>
            <MembersTab workspace={workspace} />
          </TabPanel>
          <TabPanel id="groups" keepMounted={false}>
            <GroupsTab workspace={workspace} />
          </TabPanel>
        </Tabs>
      </div>
    </Dialog>
  );
}

function MembersTab({ workspace }: { workspace: WorkspaceOut }) {
  const members = useWorkspaceMembers(workspace.id);
  const users = useInvitableUsers(workspace.id);
  const me = useMe();
  const { isAdmin, role: myRole } = useWorkspaceRole(workspace.id);
  const canGrantOwner = isAdmin || myRole === "owner";
  // Backend: POST /api/workspaces/{id}/transfer requires the "owner"
  // workspace role; superadmins bypass require_workspace_role. The hook
  // treats superadmins as owners, so this mirrors the real permission.
  const canTransferOwnership = isAdmin || myRole === "owner";
  const addMember = useAddWorkspaceMember();
  const updateRole = useUpdateWorkspaceMemberRole();
  const removeMember = useRemoveWorkspaceMember();
  const transferOwnership = useTransferOwnership();

  const [removing, setRemoving] = useState<WorkspaceMemberOut | null>(null);
  const [transferTargetId, setTransferTargetId] = useState("");
  const [transferOpen, setTransferOpen] = useState(false);
  const [transferError, setTransferError] = useState<unknown>(null);

  const availableUsers = (users.data ?? []).filter(
    (u) => !members.data?.some((m) => m.user_id === u.id),
  );
  const ownerCount = (members.data ?? []).filter((m) => m.role === "owner").length;
  // /api/me returns the Admin row id for superadmins, while WorkspaceMember
  // rows reference User ids, so self-exclusion only applies to regular users.
  const selfUserId = me.data?.role === "user" ? me.data.id : null;
  // Group-sourced rows are accepted by the transfer endpoint, but group sync
  // can later delete the row and orphan the workspace, so keep them out of the
  // picker (direct API calls can still target them; see the slice report).
  const transferCandidates = (members.data ?? []).filter(
    (m) => !m.source_group_id && m.user_id !== selfUserId,
  );
  const transferTarget = transferCandidates.find((m) => String(m.user_id) === transferTargetId);

  const changeRole = async (member: WorkspaceMemberOut, role: WorkspaceRole) => {
    try {
      await updateRole.mutateAsync({
        workspaceId: workspace.id,
        userId: member.user_id,
        body: { role },
      });
      toast.success("Role updated");
    } catch (err) {
      toast.error("Failed to update role", { description: errorDetail(err) });
    }
  };

  // The backend rejects demoting or removing the last owner with a 400, so
  // those controls are disabled with the reason instead of offering a
  // confirmed action that can only fail.
  const isLastOwner = (m: WorkspaceMemberOut) => m.role === "owner" && ownerCount <= 1;

  const roleControl = (m: WorkspaceMemberOut) => {
    if (!canGrantOwner && m.role === "owner") {
      return (
        <Badge variant="success" title="Only a workspace owner can change an owner's role">
          owner
        </Badge>
      );
    }
    const lastOwner = isLastOwner(m);
    return (
      <Select
        aria-label={`Role for ${m.username}`}
        className="h-7 w-auto px-2 text-xs"
        value={m.role}
        disabled={lastOwner}
        title={
          lastOwner
            ? "The last owner's role can't be changed. Transfer ownership or grant the owner role to someone else first."
            : undefined
        }
        onChange={(e) => void changeRole(m, e.target.value as WorkspaceRole)}
      >
        <option value="member">member</option>
        <option value="admin">admin</option>
        {canGrantOwner || m.role === "owner" ? (
          <option value="owner" disabled={!canGrantOwner}>
            owner
          </option>
        ) : null}
      </Select>
    );
  };

  const removeControl = (m: WorkspaceMemberOut) => {
    const lastOwner = isLastOwner(m);
    return (
      <Button
        variant="ghost"
        size="icon"
        disabled={lastOwner}
        title={
          lastOwner ? "The last owner can't be removed. Transfer ownership first." : "Remove member"
        }
        aria-label={
          lastOwner
            ? `Remove ${m.username} from ${workspace.name} (last owner can't be removed)`
            : `Remove ${m.username} from ${workspace.name}`
        }
        onClick={() => setRemoving(m)}
      >
        <Trash2 className="h-4 w-4 text-danger-500" />
      </Button>
    );
  };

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
        <Badge
          variant={m.role === "owner" ? "success" : m.role === "admin" ? "warning" : "neutral"}
        >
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
            <span className="text-xs text-fg-faint">Managed by group</span>
          ) : (
            <>
              {roleControl(m)}
              {removeControl(m)}
            </>
          )}
        </div>
      ),
    },
  ];

  return (
    <div className="flex flex-col gap-4">
      <AddMemberForm<WorkspaceRole>
        idPrefix="ws-member"
        members={availableUsers.map((u) => ({ id: u.id, label: u.username }))}
        roles={[
          { value: "member" },
          { value: "admin" },
          ...(canGrantOwner ? [{ value: "owner" } as const] : []),
        ]}
        defaultRole="member"
        pending={addMember.isPending}
        loadError={users.isError ? users.error : undefined}
        onRetry={() => users.refetch()}
        roleSelectClassName="h-9"
        onSubmit={async ({ memberId, role }) => {
          try {
            await addMember.mutateAsync({
              workspaceId: workspace.id,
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
        columns={columns}
        data={members.data ?? []}
        keyExtractor={(m) => m.user_id}
        loading={members.isLoading}
        error={members.error}
        onRetry={() => members.refetch()}
        density="compact"
        containerClassName="max-h-80 overflow-y-auto"
        caption={`Members of ${workspace.name}`}
        emptyState={
          <EmptyState
            icon={<Users className="h-8 w-8" />}
            title="No members"
            description="Add users to grant them access to this workspace."
          />
        }
        renderCard={(m) => (
          <MobileRecordCard
            title={m.username}
            subtitle={m.email ?? undefined}
            status={
              <Badge
                variant={
                  m.role === "owner" ? "success" : m.role === "admin" ? "warning" : "neutral"
                }
              >
                {m.role}
              </Badge>
            }
            meta={
              m.source_group_id
                ? [
                    {
                      label: "Source",
                      value: `via ${m.source_group_name ?? `group #${m.source_group_id}`}`,
                    },
                  ]
                : undefined
            }
            actions={
              m.source_group_id ? (
                <span className="text-xs text-fg-faint">Managed by group</span>
              ) : (
                <>
                  {roleControl(m)}
                  {removeControl(m)}
                </>
              )
            }
          />
        )}
      />

      {canTransferOwnership && transferCandidates.length > 0 ? (
        <div className="flex flex-col gap-2 rounded-md border border-border-default p-3">
          <div>
            <p className="text-sm font-medium text-fg">Transfer ownership</p>
            <p className="text-xs text-fg-muted">
              Make another member the owner. The new owner can manage access, sharing and member
              roles; if you are an owner, your role becomes admin. Deleting the workspace stays with
              superadmins.
            </p>
          </div>
          <div className="flex flex-col gap-2 sm:flex-row sm:items-end">
            <Combobox
              className="w-full sm:flex-1"
              label="New owner"
              options={transferCandidates.map((m) => ({
                value: String(m.user_id),
                label: m.username,
                description: m.email ?? undefined,
              }))}
              value={transferTargetId}
              onChange={setTransferTargetId}
              placeholder="Select a member…"
              emptyMessage="No members match"
            />
            <Button
              variant="secondary"
              className="w-full sm:w-auto"
              disabled={!transferTargetId}
              onClick={() => {
                setTransferError(null);
                setTransferOpen(true);
              }}
            >
              Transfer ownership
            </Button>
          </div>
        </div>
      ) : null}

      {removing ? (
        <ConfirmDialog
          open
          onOpenChange={(open) => !open && setRemoving(null)}
          title={`Remove ${removing.username} from ${workspace.name}?`}
          description={`${removing.username} loses access to this workspace and everything in it immediately. Their role is ${removing.role}. This does not delete their account.`}
          confirmLabel={`Remove ${removing.username}`}
          loading={removeMember.isPending}
          onConfirm={async () => {
            try {
              await removeMember.mutateAsync({
                workspaceId: workspace.id,
                userId: removing.user_id,
              });
              toast.success("Member removed");
              setRemoving(null);
            } catch (err) {
              toast.error("Failed to remove member", { description: errorDetail(err) });
            }
          }}
        />
      ) : null}

      {transferOpen && transferTarget ? (
        <ConfirmDialog
          open
          onOpenChange={(open) => {
            if (!open) {
              setTransferOpen(false);
              setTransferError(null);
            }
          }}
          title={`Transfer ownership of ${workspace.name}?`}
          description={`${transferTarget.username} becomes the owner and can manage access, sharing and member roles. If you are an owner, your role changes to admin, so you can no longer transfer ownership or grant the owner role unless the new owner promotes you back.`}
          confirmLabel={`Make ${transferTarget.username} owner`}
          variant="primary"
          loading={transferOwnership.isPending}
          error={
            transferError ? (
              <Alert variant="error" role="alert">
                <p className="font-medium">Ownership transfer failed</p>
                <p>{errorDetail(transferError)}</p>
              </Alert>
            ) : undefined
          }
          onConfirm={async () => {
            try {
              await transferOwnership.mutateAsync({
                workspaceId: workspace.id,
                newOwnerId: transferTarget.user_id,
              });
              toast.success(`${transferTarget.username} is now the owner`);
              setTransferOpen(false);
              setTransferTargetId("");
            } catch (err) {
              setTransferError(err);
            }
          }}
        />
      ) : null}
    </div>
  );
}

function GroupsTab({ workspace }: { workspace: WorkspaceOut }) {
  const groups = useInvitableGroups(workspace.id);
  const shared = useWorkspaceGroups(workspace.id);
  const { isAdmin, role: myRole } = useWorkspaceRole(workspace.id);
  const canGrantOwner = isAdmin || myRole === "owner";
  const share = useShareWorkspaceGroup();
  const unshare = useUnshareWorkspaceGroup();
  const [selectedGroup, setSelectedGroup] = useState("");
  const [selectedRole, setSelectedRole] = useState<WorkspaceRole>("member");

  const availableGroups = (groups.data ?? []).filter(
    (g) => !shared.data?.some((s) => s.id === g.id),
  );

  return (
    <div className="flex flex-col gap-4">
      <form
        className="flex flex-col gap-2 sm:flex-row sm:items-end"
        onSubmit={async (e) => {
          e.preventDefault();
          if (!selectedGroup) return;
          try {
            await share.mutateAsync({
              workspaceId: workspace.id,
              body: { group_id: Number(selectedGroup), role: selectedRole },
            });
            toast.success("Group shared");
            setSelectedGroup("");
          } catch (err) {
            toast.error("Failed to share group", { description: errorDetail(err) });
          }
        }}
      >
        {groups.isError ? (
          <div className="w-full sm:flex-1">
            <ApiErrorView
              error={groups.error}
              title="Could not load groups"
              onRetry={() => groups.refetch()}
            />
          </div>
        ) : (
          <Combobox
            className="w-full sm:flex-1"
            label="Share with group"
            options={availableGroups.map((g) => ({ value: String(g.id), label: g.name }))}
            value={selectedGroup}
            onChange={setSelectedGroup}
            placeholder="Select a group…"
            emptyMessage="No groups match"
          />
        )}
        <Field label="Role" htmlFor="ws-share-role" className="w-full sm:w-auto">
          <Select
            id="ws-share-role"
            className="h-9 w-full sm:w-auto"
            value={selectedRole}
            onChange={(e) => setSelectedRole(e.target.value as WorkspaceRole)}
          >
            <option value="member">member</option>
            <option value="admin">admin</option>
            {canGrantOwner ? <option value="owner">owner</option> : null}
          </Select>
        </Field>
        <Button
          type="submit"
          className="w-full sm:w-auto"
          loading={share.isPending}
          disabled={!selectedGroup}
        >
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
                aria-label={`Stop sharing ${g.name} with ${workspace.name}`}
                onClick={async () => {
                  try {
                    await unshare.mutateAsync({ workspaceId: workspace.id, groupId: g.id });
                    toast.success("Group unshared");
                  } catch (err) {
                    toast.error("Failed to unshare group", { description: errorDetail(err) });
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
        density="compact"
        containerClassName="max-h-80 overflow-y-auto"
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
