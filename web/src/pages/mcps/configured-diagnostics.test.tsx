import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useAuthRole, useContainerLogs, useMcpEvents } from "../../api/hooks";
import type { McpConnectionEventOut, McpOut } from "../../api/types";
import { LogsDialog, McpDiagnosticsPanel } from "./configured-diagnostics";

vi.mock("../../api/hooks", () => ({
  useAuthRole: vi.fn(),
  useContainerLogs: vi.fn(),
  useMcpEvents: vi.fn(),
}));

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
    tool_count: 2,
    tools: ["alpha__one", "alpha__two"],
    last_seen: 1_800_000_000,
    last_attempt_at: 1_800_000_100,
    next_retry_at: null,
    diagnostic: null,
    error: null,
    persistent: true,
    data_path: "/var/lib/mcp-gateway/alpha",
    container_status: "running",
    redacted_env: [],
    container: {
      image: "example/alpha",
      tag: "latest",
      env: {},
      mounts: [],
      volumes: [],
    },
    workspace_id: 1,
    ...overrides,
  } as McpOut;
}

const events: McpConnectionEventOut[] = [
  {
    id: 7,
    mcp_id: 1,
    ts: "2026-12-22T10:00:00Z",
    operation: "connect",
    phase: "list_tools",
    status: "error",
    code: "run_failed",
    message: "container exited",
    duration_ms: 120,
    tool_count: 5,
    retry_at: "2026-12-22T10:01:00Z",
  },
];

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(useAuthRole).mockReturnValue({ isAdmin: true, ready: true });
  vi.mocked(useMcpEvents).mockReturnValue({
    data: events,
    isLoading: false,
    error: null,
    isFetching: false,
    refetch: vi.fn(),
  } as never);
  vi.mocked(useContainerLogs).mockImplementation(
    (_id, tail) =>
      ({
        data: { logs: `log tail ${tail}` },
        isLoading: false,
        isError: false,
        error: null,
        isFetching: false,
        refetch: vi.fn(),
      }) as never,
  );
});

describe("McpDiagnosticsPanel", () => {
  it("shows exposed tools, runtime details and rich event fields", () => {
    render(
      <McpDiagnosticsPanel
        mcp={mcp()}
        lastOp={{
          kind: "test",
          ok: true,
          at: Date.now(),
          summary: "Test passed (2 tools)",
          tools: ["alpha__one", "alpha__two"],
        }}
      />,
    );

    expect(screen.getByText("Exposed tools (2)")).toBeInTheDocument();
    expect(screen.getAllByText("alpha__one").length).toBeGreaterThan(0);
    expect(screen.getAllByText("alpha__two").length).toBeGreaterThan(0);
    expect(screen.getAllByText(/\/var\/lib\/mcp-gateway\/alpha/).length).toBeGreaterThan(0);
    expect(screen.getAllByText("running").length).toBeGreaterThan(0);
    expect(screen.getByText("Last seen")).toBeInTheDocument();
    expect(screen.getByText("Connected and serving tools.")).toBeInTheDocument();

    expect(screen.getByText("list_tools")).toBeInTheDocument();
    expect(screen.getByText("120 ms")).toBeInTheDocument();
    expect(screen.getByText("5")).toBeInTheDocument();
    expect(screen.getByText(new Date("2026-12-22T10:01:00Z").toLocaleString())).toBeInTheDocument();
    expect(screen.getByText("run_failed")).toBeInTheDocument();
  });

  it("renders a dash in the retry column when no retry is scheduled", () => {
    vi.mocked(useMcpEvents).mockReturnValue({
      data: [{ ...events[0], retry_at: null }],
      isLoading: false,
      error: null,
      isFetching: false,
      refetch: vi.fn(),
    } as never);

    render(<McpDiagnosticsPanel mcp={mcp()} />);

    const row = screen.getByText("list_tools").closest("tr");
    expect(row).not.toBeNull();
    expect(row).toHaveTextContent("—");
  });

  it("offers the admin tool inventory to admins only", () => {
    const { unmount } = render(<McpDiagnosticsPanel mcp={mcp()} />);
    expect(screen.getByRole("button", { name: "Inspect tools" })).toBeInTheDocument();
    unmount();

    vi.mocked(useAuthRole).mockReturnValue({ isAdmin: false, ready: true });
    render(<McpDiagnosticsPanel mcp={mcp()} />);
    expect(screen.queryByRole("button", { name: "Inspect tools" })).not.toBeInTheDocument();
  });

  it("explains that tools appear only after a connection", () => {
    render(<McpDiagnosticsPanel mcp={mcp({ tools: [], tool_count: 0, status: "error" })} />);
    expect(
      screen.getByText("No tools discovered until this MCP is connected."),
    ).toBeInTheDocument();
  });
});

describe("LogsDialog", () => {
  it("requests the selected bounded tail and refreshes on demand", () => {
    const refetch = vi.fn();
    vi.mocked(useContainerLogs).mockImplementation(
      (_id, tail) =>
        ({
          data: { logs: `log tail ${tail}` },
          isLoading: false,
          isError: false,
          error: null,
          isFetching: false,
          refetch,
        }) as never,
    );

    render(<LogsDialog mcp={mcp()} onClose={vi.fn()} />);

    expect(useContainerLogs).toHaveBeenLastCalledWith(1, 200);
    fireEvent.change(screen.getByLabelText("Lines"), { target: { value: "1000" } });
    expect(useContainerLogs).toHaveBeenLastCalledWith(1, 1000);
    expect(screen.getByText("log tail 1000")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    expect(refetch).toHaveBeenCalled();
  });

  it("downloads the loaded log text and revokes the blob URL after the click", async () => {
    const createObjectURL = vi.fn(() => "blob:logs");
    const revokeObjectURL = vi.fn();
    Object.defineProperty(URL, "createObjectURL", { value: createObjectURL, configurable: true });
    Object.defineProperty(URL, "revokeObjectURL", { value: revokeObjectURL, configurable: true });
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});

    render(<LogsDialog mcp={mcp()} onClose={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: "Download" }));

    expect(createObjectURL).toHaveBeenCalledWith(expect.any(Blob));
    expect(click).toHaveBeenCalled();
    await waitFor(() => expect(revokeObjectURL).toHaveBeenCalledWith("blob:logs"));
    click.mockRestore();
  });
});
