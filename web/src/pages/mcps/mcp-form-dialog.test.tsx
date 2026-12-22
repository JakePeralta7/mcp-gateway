import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { McpCatalogEntryOut } from "../../api/types";
import { McpFormDialog } from "./mcp-form-dialog";

// Radix Switch/use-size measures with ResizeObserver, absent in jsdom.
class ResizeObserverStub {
  observe() {}
  unobserve() {}
  disconnect() {}
}
globalThis.ResizeObserver = ResizeObserverStub as unknown as typeof ResizeObserver;

const mocks = vi.hoisted(() => ({
  catalogData: [] as McpCatalogEntryOut[],
  create: vi.fn(),
  update: vi.fn(),
}));

vi.mock("../../contexts/workspace-context", () => ({
  useWorkspace: () => ({ workspace: { id: 1, name: "WS" } }),
}));

vi.mock("../../api/hooks", () => ({
  useMcpCatalog: () => ({
    data: mocks.catalogData,
    isLoading: false,
    isError: false,
    error: null,
    refetch: vi.fn(),
  }),
  useCreateMcp: () => ({ mutateAsync: mocks.create, isPending: false }),
  useUpdateMcp: () => ({ mutateAsync: mocks.update, isPending: false }),
}));

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

function catalogEntry(overrides: Partial<McpCatalogEntryOut> = {}): McpCatalogEntryOut {
  return {
    key: "alpha",
    name: "Alpha",
    description: "Alpha MCP",
    image: "example/alpha:1.0.0",
    command: [],
    env: [
      {
        name: "TOKEN",
        description: "credential",
        required: true,
        default: "secret-default",
        secret: true,
      },
    ],
    persistent: false,
    data_path: null,
    tool_annotations: {},
    transport: "http",
    container_port: 8080,
    path: "/mcp",
    publish: true,
    network: null,
    disable_network: false,
    headers: {},
    high_privilege: true,
    ...overrides,
  };
}

function renderDialog(initialCatalogKey?: string) {
  const onOpenChange = vi.fn();
  const view = render(
    <McpFormDialog
      open
      onOpenChange={onOpenChange}
      initialCatalogKey={initialCatalogKey}
      onSaved={() => {}}
    />,
  );
  return { ...view, onOpenChange };
}

beforeEach(() => {
  vi.clearAllMocks();
  mocks.catalogData = [
    catalogEntry(),
    catalogEntry({
      key: "beta",
      name: "Beta",
      description: "Beta MCP",
      high_privilege: false,
      transport: "stdio",
      container_port: null,
      env: [],
    }),
  ];
});

describe("McpFormDialog catalog preset", () => {
  it("repeats catalog badges and the high-privilege warning in the preset", () => {
    renderDialog("alpha");
    expect(screen.getByText("High privilege")).toBeInTheDocument();
    expect(screen.getByText(/whole-MCP wildcard policy grants are rejected/i)).toBeInTheDocument();
    expect(screen.getByText("HTTP :8080")).toBeInTheDocument();
    expect(screen.getByText("1 env var")).toBeInTheDocument();
    expect(screen.getByText("Gateway network")).toBeInTheDocument();
    // A secret default is never used as a placeholder (schema forbids it anyway).
    expect(screen.getByLabelText("TOKEN")).toHaveAttribute("placeholder", "");
  });

  it("keeps user edits when catalog data refetches", () => {
    const view = renderDialog("alpha");
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Edited name" } });

    mocks.catalogData = [
      catalogEntry({ description: "Refetched description" }),
      ...mocks.catalogData.slice(1),
    ];
    view.rerender(
      <McpFormDialog open onOpenChange={vi.fn()} initialCatalogKey="alpha" onSaved={() => {}} />,
    );

    expect(screen.getByLabelText("Name")).toHaveValue("Edited name");
  });

  it("reseeds when the preset target changes", async () => {
    const view = renderDialog("alpha");
    expect(screen.getByLabelText("Name")).toHaveValue("Alpha");

    view.rerender(
      <McpFormDialog open onOpenChange={vi.fn()} initialCatalogKey="beta" onSaved={() => {}} />,
    );

    await waitFor(() => expect(screen.getByLabelText("Name")).toHaveValue("Beta"));
  });
});
