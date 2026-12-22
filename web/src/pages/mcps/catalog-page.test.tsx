import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "../../api/client";
import type { AdminCatalogEntryOut, McpCatalogEntryOut, McpOut } from "../../api/types";
import { CatalogPage } from "./catalog-page";

const mocks = vi.hoisted(() => ({
  meRole: "admin" as "admin" | "user",
  fetching: false,
  adminRefetch: vi.fn(),
  deleteMutate: vi.fn(),
  reloadMutate: vi.fn(),
  toastSuccess: vi.fn(),
  toastError: vi.fn(),
}));

function entry(overrides: Partial<AdminCatalogEntryOut> = {}): AdminCatalogEntryOut {
  return {
    key: "alpha",
    name: "Alpha",
    description: "Alpha MCP",
    image: "example/alpha:1.0.0",
    command: [],
    env: [],
    persistent: false,
    data_path: null,
    tool_annotations: {},
    transport: "stdio",
    container_port: null,
    path: "/mcp",
    publish: true,
    network: null,
    disable_network: false,
    headers: {},
    high_privilege: false,
    source: "builtin",
    seed_hash: "a".repeat(64),
    drifted: false,
    revision: 3,
    updated_at: null,
    updated_by: "admin",
    ...overrides,
  };
}

/** Member/global catalog shape: no admin metadata at all. */
function memberEntry(overrides: Partial<McpCatalogEntryOut> = {}): McpCatalogEntryOut {
  return {
    key: "alpha",
    name: "Alpha",
    description: "Alpha MCP",
    image: "example/alpha:1.0.0",
    command: [],
    env: [],
    persistent: false,
    data_path: null,
    tool_annotations: {},
    transport: "stdio",
    container_port: null,
    path: "/mcp",
    publish: true,
    network: null,
    disable_network: false,
    headers: {},
    high_privilege: false,
    ...overrides,
  };
}

const mcp = { id: 1, name: "alpha-mcp", catalog_key: "alpha" } as McpOut;

vi.mock("../../contexts/workspace-context", () => ({
  useWorkspace: () => ({ workspace: { id: 1, name: "WS" } }),
}));

vi.mock("../../api/hooks", () => ({
  useAuthRole: () => ({ isAdmin: mocks.meRole === "admin", ready: true }),
  useAdminCatalog: () => ({
    data: { revision: 7, entries: [entry()] },
    isLoading: false,
    isError: false,
    error: null,
    refetch: mocks.adminRefetch,
    isFetching: mocks.fetching,
  }),
  useMcpCatalog: () => ({
    data: [memberEntry()],
    isLoading: false,
    isError: false,
    error: null,
    refetch: vi.fn(),
  }),
  useMcps: () => ({ data: [mcp], isLoading: false, error: null, refetch: vi.fn() }),
  useDeleteCatalogEntry: () => ({ mutateAsync: mocks.deleteMutate, isPending: false }),
  useReloadCatalog: () => ({ mutateAsync: mocks.reloadMutate, isPending: false }),
}));

vi.mock("sonner", () => ({
  toast: { success: mocks.toastSuccess, error: mocks.toastError },
}));

vi.mock("./catalog-entry-dialog", () => ({
  CatalogEntryDialog: ({
    open,
    entry: editing,
    onOpenChange,
  }: {
    open: boolean;
    entry?: AdminCatalogEntryOut;
    onOpenChange: (open: boolean) => void;
  }) =>
    open ? (
      <div data-testid="entry-dialog">
        entry-dialog:{editing?.key ?? "new"}
        <button type="button" onClick={() => onOpenChange(false)}>
          close-entry
        </button>
      </div>
    ) : null,
}));

vi.mock("./mcp-form-dialog", () => ({
  McpFormDialog: ({ open, initialCatalogKey }: { open: boolean; initialCatalogKey?: string }) =>
    open ? <div data-testid="mcp-dialog">{initialCatalogKey ?? "none"}</div> : null,
}));

beforeEach(() => {
  vi.clearAllMocks();
  mocks.meRole = "admin";
  mocks.fetching = false;
  mocks.deleteMutate.mockReset();
  mocks.reloadMutate.mockReset();
  mocks.deleteMutate.mockResolvedValue(undefined);
  mocks.reloadMutate.mockResolvedValue({ revision: 8 });
});

describe("CatalogPage", () => {
  it("shows the revision and admin entry controls", () => {
    render(<CatalogPage />);
    expect(screen.getByText("Catalog revision 7")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "New entry" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Reload" })).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: "Add MCP" }).length).toBeGreaterThan(0);
    expect(screen.getByRole("button", { name: "Edit" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Delete" })).toBeInTheDocument();
    expect(screen.getByText("Builtin")).toBeInTheDocument();
  });

  it("keeps non-admins read-only while still browsing and searching", () => {
    mocks.meRole = "user";
    render(<CatalogPage />);
    expect(screen.getByLabelText("Search catalog")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Alpha" })).toBeInTheDocument();
    expect(screen.getByText("Configured in workspace")).toBeInTheDocument();
    // The member response carries no admin metadata, so no source badge leaks.
    expect(screen.queryByText("Builtin")).not.toBeInTheDocument();
    expect(screen.queryByText("Custom")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "New entry" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Reload" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Add MCP" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Edit" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Delete" })).not.toBeInTheDocument();
  });

  it("treats workspace admins as read-only catalog members (role user)", () => {
    // /api/me only distinguishes the catalog superadmin ("admin"); workspace
    // admins and members are both "user" and must not gain catalog writes.
    mocks.meRole = "user";
    render(<CatalogPage />);
    expect(screen.getByRole("heading", { name: "Alpha" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "New entry" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Edit" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Delete" })).not.toBeInTheDocument();
  });

  it("announces a catalog refresh as a status", () => {
    mocks.fetching = true;
    render(<CatalogPage />);
    expect(screen.getByRole("status")).toHaveTextContent("Refreshing catalog");
  });

  it("opens the create and edit dialogs", () => {
    render(<CatalogPage />);
    fireEvent.click(screen.getByRole("button", { name: "New entry" }));
    expect(screen.getByTestId("entry-dialog")).toHaveTextContent("entry-dialog:new");

    fireEvent.click(screen.getByRole("button", { name: "close-entry" }));
    fireEvent.click(screen.getByRole("button", { name: "Edit" }));
    expect(screen.getByTestId("entry-dialog")).toHaveTextContent("entry-dialog:alpha");
  });

  it("reloads the catalog through the existing mutation", async () => {
    render(<CatalogPage />);
    fireEvent.click(screen.getByRole("button", { name: "Reload" }));
    await waitFor(() => expect(mocks.reloadMutate).toHaveBeenCalledTimes(1));
    expect(mocks.toastSuccess).toHaveBeenCalledWith("Catalog reloaded");
  });

  it("lists server blockers when a delete conflicts", async () => {
    mocks.deleteMutate.mockRejectedValue(
      new ApiError({
        status: 409,
        message: "catalog entry is in use and cannot be deleted",
        body: {
          code: "catalog_in_use",
          detail: "catalog entry is in use and cannot be deleted",
          blockers: ["alpha-mcp", "beta-mcp"],
        },
      }),
    );
    render(<CatalogPage />);
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    fireEvent.click(await screen.findByRole("button", { name: "Delete catalog entry" }));

    await waitFor(() => expect(mocks.deleteMutate).toHaveBeenCalledTimes(1));
    expect(mocks.deleteMutate).toHaveBeenCalledWith({ key: "alpha", expectedRevision: 7 });
    expect(await screen.findByText("alpha-mcp")).toBeInTheDocument();
    expect(screen.getByText("beta-mcp")).toBeInTheDocument();
  });

  it("offers a reload on a stale-revision delete conflict", async () => {
    mocks.deleteMutate.mockRejectedValue(
      new ApiError({
        status: 409,
        message: "catalog changed concurrently (expected 7, current 8)",
      }),
    );
    render(<CatalogPage />);
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    fireEvent.click(await screen.findByRole("button", { name: "Delete catalog entry" }));

    fireEvent.click(await screen.findByRole("button", { name: "Reload catalog" }));
    expect(mocks.adminRefetch).toHaveBeenCalled();
  });
});
