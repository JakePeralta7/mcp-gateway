import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "../../api/client";
import type { GroupMemberOut, GroupOut, UserOut } from "../../api/types";
import { GroupsPage } from "./groups-page";

const mocks = vi.hoisted(() => ({
  groupsData: [] as GroupOut[],
  membersData: [] as GroupMemberOut[],
  usersData: [] as UserOut[],
  updateGroupMutate: vi.fn(),
  removeMemberMutate: vi.fn(),
  updateMemberMutate: vi.fn(),
  toastSuccess: vi.fn(),
  toastError: vi.fn(),
}));

vi.mock("../../api/hooks", () => ({
  useGroups: () => ({
    data: mocks.groupsData,
    isLoading: false,
    error: null,
    refetch: vi.fn(),
  }),
  useCreateGroup: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useDeleteGroup: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useUpdateGroup: () => ({ mutateAsync: mocks.updateGroupMutate, isPending: false }),
  useGroupMembers: () => ({
    data: mocks.membersData,
    isLoading: false,
    error: null,
    refetch: vi.fn(),
  }),
  useAddGroupMember: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useUpdateGroupMember: () => ({ mutateAsync: mocks.updateMemberMutate, isPending: false }),
  useRemoveGroupMember: () => ({ mutateAsync: mocks.removeMemberMutate, isPending: false }),
  useUsers: () => ({ data: mocks.usersData, isError: false, error: null, refetch: vi.fn() }),
}));

vi.mock("sonner", () => ({
  toast: { success: mocks.toastSuccess, error: mocks.toastError },
}));

const group = {
  id: 5,
  name: "engineering",
  slug: "engineering",
  description: "Builders",
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
} as GroupOut;

const member = {
  group_id: 5,
  user_id: 2,
  username: "bob",
  email: "bob@example.com",
  role: "member",
} as GroupMemberOut;

afterEach(() => {
  document.body.style.pointerEvents = "";
});

beforeEach(() => {
  vi.clearAllMocks();
  mocks.groupsData = [group];
  mocks.membersData = [member];
  mocks.usersData = [];
  mocks.updateGroupMutate.mockResolvedValue(group);
  mocks.removeMemberMutate.mockResolvedValue(undefined);
  mocks.updateMemberMutate.mockResolvedValue(member);
});

describe("GroupsPage", () => {
  it("opens a prefilled edit dialog and saves through useUpdateGroup", async () => {
    const user = userEvent.setup({ pointerEventsCheck: 0 });
    render(<GroupsPage />);

    // The list renders both the table and the mobile card, so actions repeat.
    await user.click(screen.getAllByRole("button", { name: "Edit engineering" })[0] as HTMLElement);
    expect(screen.getByLabelText("Name")).toHaveValue("engineering");
    expect(screen.getByLabelText("Description")).toHaveValue("Builders");
    expect(screen.getByRole("dialog", { name: "Edit engineering" })).toHaveTextContent(
      "slug stays unchanged",
    );

    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "platform" } });
    fireEvent.change(screen.getByLabelText("Description"), { target: { value: "Platform team" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));

    await waitFor(() =>
      expect(mocks.updateGroupMutate).toHaveBeenCalledWith({
        id: 5,
        body: { name: "platform", description: "Platform team" },
      }),
    );
    await waitFor(() => expect(mocks.toastSuccess).toHaveBeenCalledWith("Group updated"));
  });

  it("shows a 409 name conflict inline and keeps the dialog open", async () => {
    const user = userEvent.setup({ pointerEventsCheck: 0 });
    mocks.updateGroupMutate.mockRejectedValue(
      new ApiError({ status: 409, message: "group name already exists" }),
    );
    render(<GroupsPage />);

    await user.click(screen.getAllByRole("button", { name: "Edit engineering" })[0] as HTMLElement);
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));

    expect(await screen.findByText("That group name is already in use")).toBeInTheDocument();
    expect(screen.getByText("group name already exists")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save changes" })).toBeInTheDocument();
  });

  it("confirms member removal before calling the mutation", async () => {
    const user = userEvent.setup({ pointerEventsCheck: 0 });
    render(<GroupsPage />);

    await user.click(screen.getAllByRole("button", { name: "Members" })[0] as HTMLElement);
    await user.click(
      screen.getAllByRole("button", { name: "Remove bob from engineering" })[0] as HTMLElement,
    );
    const dialog = screen.getByRole("dialog", { name: "Remove bob from engineering?" });
    expect(dialog).toHaveTextContent("role: member");
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(mocks.removeMemberMutate).not.toHaveBeenCalled();

    await user.click(
      screen.getAllByRole("button", { name: "Remove bob from engineering" })[0] as HTMLElement,
    );
    fireEvent.click(screen.getByRole("button", { name: "Remove bob" }));
    await waitFor(() =>
      expect(mocks.removeMemberMutate).toHaveBeenCalledWith({ groupId: 5, userId: 2 }),
    );
  });

  it("renders the mobile record cards for the group list", () => {
    render(<GroupsPage />);
    expect(screen.getAllByText("engineering").length).toBeGreaterThan(1);
    expect(screen.getAllByText("Builders").length).toBeGreaterThan(0);
  });

  it("opens member management from the mobile card action", async () => {
    const user = userEvent.setup({ pointerEventsCheck: 0 });
    render(<GroupsPage />);

    const membersButtons = screen.getAllByRole("button", { name: "Members" });
    await user.click(membersButtons[membersButtons.length - 1] as HTMLElement);

    expect(screen.getByRole("dialog", { name: "engineering members" })).toBeInTheDocument();
  });
});
