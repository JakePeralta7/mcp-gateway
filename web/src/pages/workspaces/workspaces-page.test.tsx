import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { WorkspaceOut } from "../../api/types";
import { WorkspacesPage } from "./workspaces-page";

const mocks = vi.hoisted(() => ({
  workspacesData: [] as WorkspaceOut[],
  role: "admin" as "admin" | "user",
}));

vi.mock("../../api/hooks", () => ({
  useMe: () => ({
    data: { id: 1, username: "admin", role: mocks.role, workspaces: [] },
  }),
  useWorkspacesForCurrentUser: () => ({
    data: mocks.workspacesData,
    isLoading: false,
    isError: false,
    error: null,
    refetch: vi.fn(),
  }),
  useDeleteWorkspace: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useCreateWorkspace: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useUpdateWorkspace: () => ({ mutateAsync: vi.fn(), isPending: false }),
}));

vi.mock("../../contexts/workspace-context", () => ({
  useWorkspace: () => ({ workspace: { id: 1, name: "Alpha" } }),
}));

vi.mock("./workspace-sharing-dialog", () => ({
  WorkspaceSharingDialog: ({ workspace }: { workspace: WorkspaceOut }) => (
    <div role="dialog" aria-label={`Sharing ${workspace.name}`} />
  ),
}));

beforeEach(() => {
  mocks.role = "admin";
  mocks.workspacesData = [
    {
      id: 1,
      name: "Alpha",
      slug: "alpha",
      description: "First",
      created_at: "2026-01-01T00:00:00Z",
    } as WorkspaceOut,
    {
      id: 2,
      name: "Beta",
      slug: "beta",
      description: "Second",
      created_at: "2026-02-01T00:00:00Z",
    } as WorkspaceOut,
  ];
});

describe("WorkspacesPage", () => {
  it("renders mobile cards and labelled icon actions", () => {
    render(<WorkspacesPage />);
    expect(screen.getAllByText("Alpha").length).toBeGreaterThan(1);
    expect(
      screen.getAllByRole("button", { name: "Manage access for Alpha" }).length,
    ).toBeGreaterThan(0);
    expect(screen.getAllByRole("button", { name: "Edit Alpha" }).length).toBeGreaterThan(0);
    expect(screen.getAllByRole("button", { name: "Delete Alpha" }).length).toBeGreaterThan(0);
  });

  it("opens access management from the mobile card action", async () => {
    const user = userEvent.setup();
    render(<WorkspacesPage />);

    const manageButtons = screen.getAllByRole("button", { name: "Manage access for Alpha" });
    await user.click(manageButtons[manageButtons.length - 1] as HTMLElement);

    expect(screen.getByRole("dialog", { name: "Sharing Alpha" })).toBeInTheDocument();
  });

  it("filters the list with global search", async () => {
    const user = userEvent.setup();
    render(<WorkspacesPage />);

    await user.type(screen.getByLabelText("Search table"), "Beta");
    await waitFor(() => expect(screen.queryByText("Alpha")).not.toBeInTheDocument());
    expect(screen.getAllByText("Beta").length).toBeGreaterThan(0);
  });
});
