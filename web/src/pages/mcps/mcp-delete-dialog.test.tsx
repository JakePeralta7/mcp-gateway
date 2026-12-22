import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { McpOut } from "../../api/types";
import { McpDeleteDialog } from "./mcp-delete-dialog";

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

function mcp(overrides: Partial<McpOut> = {}): McpOut {
  return {
    id: 1,
    name: "alpha",
    description: "alpha service",
    catalog_key: "alpha",
    endpoint: "http://alpha",
    enabled: true,
    status: "connected",
    phase: "connected",
    tool_count: 3,
    tools: ["a", "b", "c"],
    last_seen: 1_800_000_000,
    diagnostic: null,
    error: null,
    persistent: false,
    data_path: null,
    container_status: "running",
    container: { image: "example/alpha", tag: "latest", env: {} },
    workspace_id: 1,
    ...overrides,
  } as McpOut;
}

function renderDialog(target: McpOut, mutateAsync = vi.fn(async () => ({}))) {
  const onClose = vi.fn();
  const onDeleted = vi.fn();
  render(
    <McpDeleteDialog
      target={target}
      onClose={onClose}
      mutation={{ mutateAsync, isPending: false }}
      onDeleted={onDeleted}
    />,
  );
  return { onClose, onDeleted, mutateAsync };
}

beforeEach(() => {
  vi.clearAllMocks();
});

describe("McpDeleteDialog", () => {
  it("names the persistent volume and data path and requires the exact MCP name", async () => {
    const { mutateAsync } = renderDialog(
      mcp({ persistent: true, data_path: "/var/lib/mcp-gateway/alpha" }),
    );

    expect(screen.getByText(/Persistent MCP data will be destroyed/i)).toBeInTheDocument();
    expect(screen.getByText(/persistent data volume attached to this MCP/i)).toBeInTheDocument();
    expect(screen.getByText("/var/lib/mcp-gateway/alpha")).toBeInTheDocument();
    expect(screen.getByText(/mounted at/i)).toHaveTextContent(/inside the container/i);
    expect(screen.getByText(/not a host path/i)).toBeInTheDocument();
    expect(screen.getAllByText(/cannot be undone/i).length).toBeGreaterThan(0);

    const confirm = screen.getByRole("button", { name: "Delete MCP and data" });
    expect(confirm).toBeDisabled();

    fireEvent.change(screen.getByLabelText(/Type alpha to confirm/i), {
      target: { value: "alph" },
    });
    expect(confirm).toBeDisabled();

    fireEvent.change(screen.getByLabelText(/Type alpha to confirm/i), {
      target: { value: "alpha" },
    });
    expect(confirm).toBeEnabled();

    fireEvent.click(confirm);
    await waitFor(() => expect(mutateAsync).toHaveBeenCalledWith(1));
  });

  it("does not claim a path when the mount target is not reported", () => {
    renderDialog(mcp({ persistent: true, data_path: null }));

    expect(screen.getByText(/persistent data volume attached to this MCP/i)).toBeInTheDocument();
    expect(screen.queryByText(/path above/i)).not.toBeInTheDocument();
    expect(screen.getByText(/mount path was not reported/i)).toBeInTheDocument();
  });

  it("keeps ephemeral copy shorter and confirms without typing a name", async () => {
    const { mutateAsync } = renderDialog(mcp({ persistent: false }));

    expect(screen.getAllByText(/ephemeral/i).length).toBeGreaterThan(0);
    expect(screen.getByText(/no persistent data volume/i)).toBeInTheDocument();
    expect(screen.queryByText(/Persistent MCP data will be destroyed/i)).not.toBeInTheDocument();
    expect(screen.queryByLabelText(/to confirm/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/path above/i)).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Delete MCP" }));
    await waitFor(() => expect(mutateAsync).toHaveBeenCalledWith(1));
  });

  it("cancel closes without calling the delete API", () => {
    const { onClose, mutateAsync } = renderDialog(mcp());
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(onClose).toHaveBeenCalledTimes(1);
    expect(mutateAsync).not.toHaveBeenCalled();
  });
});
