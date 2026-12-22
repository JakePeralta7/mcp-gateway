import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { WorkspaceMemberOut, WorkspaceOut } from "../../api/types";
import { WorkspaceSharingDialog } from "./workspace-sharing-dialog";

const mocks = vi.hoisted(() => ({
  membersData: [] as WorkspaceMemberOut[],
  myRole: "owner" as "owner" | "admin" | "member" | null,
  isAdmin: false,
  me: { id: 1, username: "alice", role: "user" } as {
    id: number;
    username: string;
    role: "user" | "admin";
  },
  addMutate: vi.fn(),
  updateRoleMutate: vi.fn(),
  removeMutate: vi.fn(),
  transferMutate: vi.fn(),
  membersRefetch: vi.fn(),
  toastSuccess: vi.fn(),
  toastError: vi.fn(),
}));

vi.mock("../../api/hooks", () => {
  const idle = () => ({ mutateAsync: vi.fn(), isPending: false });
  return {
    useWorkspaceMembers: () => ({
      data: mocks.membersData,
      isLoading: false,
      error: null,
      refetch: mocks.membersRefetch,
    }),
    useInvitableUsers: () => ({ data: [], isError: false, error: null, refetch: vi.fn() }),
    useWorkspaceRole: () => ({
      isAdmin: mocks.isAdmin,
      role: mocks.myRole,
      canManage: true,
      ready: true,
    }),
    useAddWorkspaceMember: () => ({ mutateAsync: mocks.addMutate, isPending: false }),
    useUpdateWorkspaceMemberRole: () => ({
      mutateAsync: mocks.updateRoleMutate,
      isPending: false,
    }),
    useRemoveWorkspaceMember: () => ({ mutateAsync: mocks.removeMutate, isPending: false }),
    useTransferOwnership: () => ({ mutateAsync: mocks.transferMutate, isPending: false }),
    useInvitableGroups: () => ({ data: [], isError: false, error: null, refetch: vi.fn() }),
    useWorkspaceGroups: () => ({ data: [], isLoading: false, error: null, refetch: vi.fn() }),
    useShareWorkspaceGroup: idle,
    useUnshareWorkspaceGroup: idle,
  };
});

vi.mock("../../api/me", () => ({
  useMe: () => ({ data: { ...mocks.me, workspaces: [] } }),
}));

vi.mock("sonner", () => ({
  toast: { success: mocks.toastSuccess, error: mocks.toastError },
}));

const workspace = { id: 10, name: "Alpha", slug: "alpha" } as WorkspaceOut;

function member(overrides: Partial<WorkspaceMemberOut>): WorkspaceMemberOut {
  return {
    workspace_id: 10,
    user_id: 1,
    username: "alice",
    display_name: "Alice",
    email: "alice@example.com",
    role: "owner",
    joined_at: "2026-01-01T00:00:00Z",
    source_group_id: null,
    source_group_name: null,
    ...overrides,
  };
}

function renderDialog() {
  render(<WorkspaceSharingDialog workspace={workspace} onClose={vi.fn()} />);
}

afterEach(() => {
  // Radix leaves pointer-events: none on <body> when a modal unmounts mid-test.
  document.body.style.pointerEvents = "";
});

beforeEach(() => {
  vi.clearAllMocks();
  mocks.myRole = "owner";
  mocks.isAdmin = false;
  mocks.me = { id: 1, username: "alice", role: "user" };
  mocks.membersData = [
    member({}),
    member({ user_id: 2, username: "bob", email: "bob@example.com", role: "admin" }),
    member({ user_id: 3, username: "carol", role: "member" }),
  ];
  mocks.removeMutate.mockResolvedValue(undefined);
  mocks.transferMutate.mockResolvedValue(undefined);
  mocks.updateRoleMutate.mockResolvedValue(undefined);
});

describe("WorkspaceSharingDialog ownership transfer", () => {
  it("shows the transfer action to a workspace owner", () => {
    renderDialog();
    expect(screen.getByRole("button", { name: "Transfer ownership" })).toBeInTheDocument();
  });

  it("never shows the transfer action to a plain member", () => {
    mocks.myRole = "member";
    renderDialog();
    expect(screen.queryByRole("button", { name: "Transfer ownership" })).not.toBeInTheDocument();
  });

  it("requires confirmation, names the target, and calls the transfer mutation", async () => {
    const user = userEvent.setup({ pointerEventsCheck: 0 });
    renderDialog();

    await user.click(screen.getByRole("button", { name: "New owner" }));
    await user.click(screen.getByRole("option", { name: /bob/ }));
    await user.click(screen.getByRole("button", { name: "Transfer ownership" }));

    const dialog = screen.getByRole("dialog", { name: "Transfer ownership of Alpha?" });
    expect(dialog).toHaveTextContent("bob becomes the owner");
    expect(mocks.transferMutate).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "Make bob owner" }));
    await waitFor(() =>
      expect(mocks.transferMutate).toHaveBeenCalledWith({ workspaceId: 10, newOwnerId: 2 }),
    );
    await waitFor(() => expect(mocks.toastSuccess).toHaveBeenCalledWith("bob is now the owner"));
  });

  it("keeps the dialog open and surfaces a 403 detail when the transfer fails", async () => {
    const user = userEvent.setup({ pointerEventsCheck: 0 });
    mocks.transferMutate.mockRejectedValue(new Error("insufficient_workspace_role"));
    renderDialog();

    await user.click(screen.getByRole("button", { name: "New owner" }));
    await user.click(screen.getByRole("option", { name: /bob/ }));
    await user.click(screen.getByRole("button", { name: "Transfer ownership" }));
    fireEvent.click(screen.getByRole("button", { name: "Make bob owner" }));

    expect(await screen.findByText("insufficient_workspace_role")).toBeInTheDocument();
    expect(
      screen.getByRole("dialog", { name: "Transfer ownership of Alpha?" }),
    ).toBeInTheDocument();
  });

  it("makes no transfer call when the confirmation is cancelled", async () => {
    const user = userEvent.setup({ pointerEventsCheck: 0 });
    renderDialog();

    await user.click(screen.getByRole("button", { name: "New owner" }));
    await user.click(screen.getByRole("option", { name: /bob/ }));
    await user.click(screen.getByRole("button", { name: "Transfer ownership" }));
    await user.click(screen.getByRole("button", { name: "Cancel" }));

    expect(mocks.transferMutate).not.toHaveBeenCalled();
    expect(
      screen.queryByRole("dialog", { name: "Transfer ownership of Alpha?" }),
    ).not.toBeInTheDocument();
  });

  it("excludes group-sourced members from the transfer picker", async () => {
    const user = userEvent.setup({ pointerEventsCheck: 0 });
    mocks.membersData = [
      member({}),
      member({ user_id: 2, username: "bob", role: "admin" }),
      member({
        user_id: 4,
        username: "dave",
        role: "member",
        source_group_id: 7,
        source_group_name: "Team",
      }),
    ];
    renderDialog();

    await user.click(screen.getByRole("button", { name: "New owner" }));
    expect(screen.getByRole("option", { name: /bob/ })).toBeInTheDocument();
    expect(screen.queryByRole("option", { name: /dave/ })).not.toBeInTheDocument();
  });

  it("does not exclude a member whose User id matches the superadmin's Admin id", async () => {
    const user = userEvent.setup({ pointerEventsCheck: 0 });
    mocks.me = { id: 2, username: "root", role: "admin" };
    mocks.isAdmin = true;
    mocks.myRole = null;
    renderDialog();

    await user.click(screen.getByRole("button", { name: "New owner" }));
    expect(screen.getByRole("option", { name: /bob/ })).toBeInTheDocument();
  });
});

describe("WorkspaceSharingDialog access revocation", () => {
  it("confirms member removal, makes no call on cancel, and calls the mutation on confirm", async () => {
    const user = userEvent.setup({ pointerEventsCheck: 0 });
    renderDialog();

    await user.click(
      screen.getAllByRole("button", { name: "Remove bob from Alpha" })[0] as HTMLElement,
    );
    const dialog = screen.getByRole("dialog", { name: "Remove bob from Alpha?" });
    expect(dialog).toHaveTextContent("role is admin");
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(mocks.removeMutate).not.toHaveBeenCalled();

    await user.click(
      screen.getAllByRole("button", { name: "Remove bob from Alpha" })[0] as HTMLElement,
    );
    fireEvent.click(screen.getByRole("button", { name: "Remove bob" }));
    await waitFor(() =>
      expect(mocks.removeMutate).toHaveBeenCalledWith({ workspaceId: 10, userId: 2 }),
    );
  });

  it("disables demoting and removing the last owner instead of offering a doomed action", () => {
    mocks.membersData = [member({})];
    renderDialog();

    expect(screen.getAllByLabelText("Role for alice")[0]).toBeDisabled();
    expect(
      screen.getAllByRole("button", {
        name: "Remove alice from Alpha (last owner can't be removed)",
      })[0],
    ).toBeDisabled();
    expect(screen.queryByText(/Demote the last owner/)).not.toBeInTheDocument();
    expect(mocks.updateRoleMutate).not.toHaveBeenCalled();
  });

  it("hides role and remove controls for group-managed members", () => {
    mocks.membersData = [
      member({}),
      member({
        user_id: 4,
        username: "dave",
        source_group_id: 7,
        source_group_name: "Team",
      }),
    ];
    renderDialog();

    expect(screen.getAllByText("Managed by group")[0]).toBeInTheDocument();
    expect(screen.queryByLabelText("Role for dave")).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Remove dave from Alpha" }),
    ).not.toBeInTheDocument();
  });

  it("shows an owner-role badge instead of a doomed select for workspace admins", () => {
    mocks.myRole = "admin";
    renderDialog();

    expect(screen.queryByLabelText("Role for alice")).not.toBeInTheDocument();
    expect(screen.getAllByLabelText("Role for bob").length).toBeGreaterThan(0);
  });

  it("changes a non-owner role immediately without a confirmation", async () => {
    const user = userEvent.setup({ pointerEventsCheck: 0 });
    renderDialog();

    await user.selectOptions(screen.getAllByLabelText("Role for carol")[0] as HTMLElement, "admin");
    await waitFor(() =>
      expect(mocks.updateRoleMutate).toHaveBeenCalledWith({
        workspaceId: 10,
        userId: 3,
        body: { role: "admin" },
      }),
    );
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  });
});
