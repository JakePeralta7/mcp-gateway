import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { UserOut } from "../../api/types";
import { UsersPage } from "./users-page";

const mocks = vi.hoisted(() => ({
  usersData: [] as UserOut[],
  usersCalls: [] as Array<[boolean, boolean | undefined]>,
  userState: {
    data: undefined as UserOut | undefined,
    isLoading: false,
    isError: false,
    error: null,
  },
}));

vi.mock("../../api/hooks", () => ({
  useUsers: (enabled: boolean, accountEnabled?: boolean) => {
    mocks.usersCalls.push([enabled, accountEnabled]);
    return {
      data: mocks.usersData,
      isLoading: false,
      error: null,
      refetch: vi.fn(),
    };
  },
  useUser: () => ({ ...mocks.userState, refetch: vi.fn() }),
  useUpdateUser: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useDeleteUser: () => ({ mutateAsync: vi.fn(), isPending: false }),
}));

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

function user(overrides: Partial<UserOut>): UserOut {
  return {
    id: 1,
    username: "alice",
    display_name: "Alice",
    email: "alice@example.com",
    enabled: true,
    workspace_count: 2,
    created_at: "2026-01-01T00:00:00Z",
    ...overrides,
  };
}

beforeEach(() => {
  vi.clearAllMocks();
  mocks.usersCalls = [];
  mocks.usersData = [
    user({}),
    user({ id: 2, username: "bob", display_name: "Bob", email: "bob@example.com", enabled: false }),
  ];
  mocks.userState = { data: undefined, isLoading: false, isError: false, error: null };
});

describe("UsersPage", () => {
  it("passes the enabled filter to the users query", async () => {
    const userEventSetup = userEvent.setup();
    render(<UsersPage />);

    await userEventSetup.selectOptions(screen.getByLabelText("Status"), "enabled");
    await waitFor(() => expect(mocks.usersCalls.at(-1)).toEqual([true, true]));

    await userEventSetup.selectOptions(screen.getByLabelText("Status"), "disabled");
    await waitFor(() => expect(mocks.usersCalls.at(-1)).toEqual([true, false]));
  });

  it("filters rows with the DataTable global search", async () => {
    const userEventSetup = userEvent.setup();
    render(<UsersPage />);

    await userEventSetup.type(screen.getByLabelText("Search table"), "bob");
    await waitFor(() => expect(screen.queryByText("alice")).not.toBeInTheDocument());
    expect(screen.getAllByText("bob").length).toBeGreaterThan(0);
  });

  it("renders mobile record cards alongside the table", () => {
    render(<UsersPage />);
    expect(screen.getAllByText("alice").length).toBeGreaterThan(1);
    expect(screen.getAllByText("Disabled").length).toBeGreaterThan(0);
  });

  it("fires delete from the mobile card action", async () => {
    const userEventSetup = userEvent.setup();
    render(<UsersPage />);

    const deleteButtons = screen.getAllByRole("button", { name: "Delete alice" });
    await userEventSetup.click(deleteButtons[deleteButtons.length - 1] as HTMLElement);

    expect(screen.getByRole("dialog", { name: "Delete alice?" })).toBeInTheDocument();
  });

  it("shows a loading state inside the edit dialog instead of a blank dialog", async () => {
    const userEventSetup = userEvent.setup();
    mocks.userState = { data: undefined, isLoading: true, isError: false, error: null };
    render(<UsersPage />);

    await userEventSetup.click(
      screen.getAllByRole("button", { name: "Edit alice" })[0] as HTMLElement,
    );

    expect(screen.getByRole("dialog", { name: "Edit user" })).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("Loading user…");
  });

  it("offers a clear-filter empty state when the status filter matches nothing", async () => {
    const userEventSetup = userEvent.setup();
    mocks.usersData = [];
    render(<UsersPage />);

    await userEventSetup.selectOptions(screen.getByLabelText("Status"), "disabled");
    expect(screen.getByText("No users match this filter")).toBeInTheDocument();
    await userEventSetup.click(screen.getByRole("button", { name: "Clear status filter" }));
    expect(screen.getByText("No users yet")).toBeInTheDocument();
  });
});
