import {
  createMemoryHistory,
  createRootRoute,
  createRoute,
  createRouter,
  Outlet,
  RouterProvider,
  stripSearchParams,
  useLocation,
  useNavigate,
  useRouter,
} from "@tanstack/react-router";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { McpOut } from "../../api/types";
import { validateConfiguredMcpSearch } from "../../lib/route-search";
import { ConfiguredPage } from "./configured-page";

function mcp(overrides: Partial<McpOut>): McpOut {
  const name = overrides.name ?? "alpha";
  return {
    id: 1,
    name,
    description: `${name} service`,
    catalog_key: name,
    endpoint: `http://${name}`,
    enabled: true,
    status: "connected",
    phase: null,
    tool_count: 3,
    last_seen: 1_800_000_000,
    diagnostic: null,
    error: null,
    image: "example/alpha:latest",
    command: [],
    container: { image: "example/alpha", tag: "latest", env: {}, mounts: [], volumes: [] },
    persistent: false,
    data_path: null,
    env: [],
    workspace_id: 1,
    ...overrides,
  } as McpOut;
}

const mocks = vi.hoisted(() => ({
  mcps: [] as McpOut[],
  isAdmin: false,
  roleReady: true,
  refetch: vi.fn(),
  testMutate: vi.fn(async () => ({
    ok: true,
    tools: ["alpha__one"],
    diagnostic: { message: "" },
  })),
}));

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

vi.mock("../../contexts/workspace-context", () => ({
  useWorkspace: () => ({ workspace: { id: 1, name: "WS" } }),
}));

vi.mock("../../api/hooks", () => {
  const mutation = () => ({
    mutateAsync: vi.fn(async () => ({ ok: true, tools: [], image: "img", status: "connected" })),
    isPending: false,
  });
  return {
    useAuthRole: () => ({ isAdmin: mocks.isAdmin, ready: mocks.roleReady }),
    useMcps: () => ({
      data: mocks.mcps,
      isLoading: false,
      isFetching: false,
      isError: false,
      error: null,
      refetch: mocks.refetch,
    }),
    useUpdateMcp: mutation,
    useDeleteMcp: mutation,
    useCreateMcp: mutation,
    useMcpCatalog: () => ({
      data: [],
      isLoading: false,
      isError: false,
      error: null,
      refetch: vi.fn(),
    }),
    usePreflightMcp: mutation,
    useTestMcp: () => ({ mutateAsync: mocks.testMutate, isPending: false }),
    useMcpEvents: () => ({
      data: [],
      isLoading: false,
      error: null,
      isFetching: false,
      refetch: vi.fn(),
    }),
    useContainerLogs: () => ({
      data: { logs: "" },
      isLoading: false,
      isError: false,
      error: null,
      isFetching: false,
      refetch: vi.fn(),
    }),
    useReconnectMcp: mutation,
    usePullMcpImage: mutation,
  };
});

function Probe() {
  const router = useRouter();
  const location = useLocation();
  return (
    <div>
      <span data-testid="location">
        {location.pathname}
        {location.searchStr}
      </span>
      <button type="button" onClick={() => router.history.back()}>
        probe-back
      </button>
      <button type="button" onClick={() => router.history.forward()}>
        probe-forward
      </button>
    </div>
  );
}

function renderAt(initialPath: string) {
  const rootRoute = createRootRoute({
    component: () => (
      <>
        <Probe />
        <Outlet />
      </>
    ),
  });
  const protectedRoute = createRoute({
    getParentRoute: () => rootRoute,
    id: "protected",
    component: Outlet,
  });
  const mcpsLayoutRoute = createRoute({
    getParentRoute: () => protectedRoute,
    path: "/mcps",
    component: Outlet,
  });
  const configuredRoute = createRoute({
    getParentRoute: () => mcpsLayoutRoute,
    path: "/configured",
    validateSearch: validateConfiguredMcpSearch,
    search: {
      middlewares: [stripSearchParams({ health: "all", enabled: "all", sort: "attention" })],
    },
    component: ConfiguredPage,
  });
  const catalogRoute = createRoute({
    getParentRoute: () => mcpsLayoutRoute,
    path: "/catalog",
    component: () => null,
  });
  const startRoute = createRoute({
    getParentRoute: () => rootRoute,
    path: "/",
    component: function StartPage() {
      const navigate = useNavigate();
      return (
        <button type="button" onClick={() => void navigate({ to: "/mcps/configured" })}>
          go-configured
        </button>
      );
    },
  });
  const router = createRouter({
    routeTree: rootRoute.addChildren([
      protectedRoute.addChildren([mcpsLayoutRoute.addChildren([configuredRoute, catalogRoute])]),
      startRoute,
    ]),
    history: createMemoryHistory({ initialEntries: [initialPath] }),
  });
  return render(<RouterProvider router={router} />);
}

function locationText(): string {
  return decodeURIComponent((screen.getByTestId("location").textContent ?? "").replace(/\+/g, " "));
}

function bodyRowNames(): string[] {
  const rows = document.querySelectorAll("tbody tr");
  return [...rows].map((row) => row.textContent ?? "");
}

beforeEach(() => {
  vi.clearAllMocks();
  mocks.isAdmin = false;
  mocks.roleReady = true;
  mocks.mcps = [
    mcp({ id: 3, name: "gamma", catalog_key: "gamma", enabled: false, status: "disabled" }),
    mcp({ id: 2, name: "beta", catalog_key: "beta", status: "error", error: "boom" }),
    mcp({ id: 1, name: "alpha", catalog_key: "alpha" }),
  ];
});

describe("ConfiguredPage URL state", () => {
  it("default mount writes no params and shows all rows (attention order)", async () => {
    renderAt("/mcps/configured");
    expect(await screen.findByText("3 MCPs")).toBeInTheDocument();
    expect(locationText()).toBe("/mcps/configured");
    const names = bodyRowNames();
    expect(names.join(" ")).toContain("beta");
  });

  it("deep-link restores search + filters + sort", async () => {
    renderAt("/mcps/configured?q=alpha&health=connected&sort=name");
    expect(await screen.findByText("1 of 3 MCPs")).toBeInTheDocument();
    expect(screen.getByLabelText("Search configured MCPs")).toHaveValue("alpha");
    expect(screen.getByLabelText("Filter by health")).toHaveValue("connected");
    expect(screen.getByLabelText("Sort MCPs")).toHaveValue("name");
  });

  it("invalid params fall back per-param, keeping the valid subset", async () => {
    renderAt("/mcps/configured?q=beta&health=bogus&enabled=yes&sort=random");
    expect(await screen.findByText("1 of 3 MCPs")).toBeInTheDocument();
    expect(screen.getByLabelText("Filter by health")).toHaveValue("all");
    expect(screen.getByLabelText("Filter by enabled state")).toHaveValue("all");
    expect(screen.getByLabelText("Sort MCPs")).toHaveValue("attention");
    expect(bodyRowNames().join(" ")).toContain("beta");
  });

  it("sort=name deep-link orders rows by name", async () => {
    renderAt("/mcps/configured?sort=name");
    await screen.findByText("3 MCPs");
    const names = bodyRowNames();
    const alphaAt = names.findIndex((n) => n.includes("alpha"));
    const betaAt = names.findIndex((n) => n.includes("beta"));
    expect(alphaAt).toBeGreaterThanOrEqual(0);
    expect(betaAt).toBeGreaterThan(alphaAt);
  });

  it("typing in search replaces ?q= (Back does not walk keystrokes)", async () => {
    renderAt("/mcps/configured");
    const search = await screen.findByLabelText("Search configured MCPs");
    await screen.findByText("3 MCPs");

    fireEvent.change(search, { target: { value: "alpha" } });
    await waitFor(() => expect(locationText()).toContain("q=alpha"));
    await waitFor(() => expect(bodyRowNames().join(" ")).not.toContain("beta"));
    expect(bodyRowNames().join(" ")).toContain("alpha");

    fireEvent.click(screen.getByRole("button", { name: "probe-back" }));
    await waitFor(() => expect(locationText()).toContain("q=alpha"));
    expect(screen.getByLabelText("Search configured MCPs")).toHaveValue("alpha");
  });

  it("discrete filter change pushes; Back/Forward restore", async () => {
    renderAt("/mcps/configured");
    const health = await screen.findByLabelText("Filter by health");
    await screen.findByText("3 MCPs");

    fireEvent.change(health, { target: { value: "needs_attention" } });
    await waitFor(() => expect(locationText()).toContain("health=needs_attention"));
    await waitFor(() => expect(screen.getByText("1 of 3 MCPs")).toBeInTheDocument());

    fireEvent.click(screen.getByRole("button", { name: "probe-back" }));
    await waitFor(() => expect(health).toHaveValue("all"));
    expect(locationText()).not.toContain("health=");
    expect(await screen.findByText("3 MCPs")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "probe-forward" }));
    await waitFor(() => expect(health).toHaveValue("needs_attention"));
  });

  it("Clear resets q/health/enabled params but keeps sort", async () => {
    renderAt("/mcps/configured?q=alpha&health=connected&sort=name");
    await screen.findByText("1 of 3 MCPs");

    fireEvent.click(screen.getByRole("button", { name: "Clear" }));
    await waitFor(() => expect(locationText()).not.toContain("health="));
    expect(locationText()).not.toContain("q=");
    expect(screen.getByLabelText("Sort MCPs")).toHaveValue("name");
    await waitFor(() => expect(screen.getByText("3 MCPs")).toBeInTheDocument());
  });

  it("navigation from elsewhere lands on clean defaults", async () => {
    renderAt("/");
    fireEvent.click(await screen.findByRole("button", { name: "go-configured" }));
    await screen.findByText("3 MCPs");
    expect(locationText()).toBe("/mcps/configured");
  });

  it("?q= cross-link prefilters the list and fills the search box", async () => {
    renderAt("/mcps/configured?q=gamma");
    expect(await screen.findByText("1 of 3 MCPs")).toBeInTheDocument();
    expect(screen.getByLabelText("Search configured MCPs")).toHaveValue("gamma");
    const names = bodyRowNames().join(" ");
    expect(names).toContain("gamma");
    expect(names).not.toContain("alpha");
    expect(names).not.toContain("beta");
  });

  it("Refresh refetches the configured MCP list", async () => {
    renderAt("/mcps/configured");
    await screen.findByText("3 MCPs");
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    expect(mocks.refetch).toHaveBeenCalledTimes(1);
  });

  it("admins can run Test connection from the row", async () => {
    mocks.isAdmin = true;
    renderAt("/mcps/configured");
    await screen.findByText("3 MCPs");
    fireEvent.click(screen.getAllByRole("button", { name: "Test connection for alpha" })[0]);
    await waitFor(() => expect(mocks.testMutate).toHaveBeenCalledWith(1));
  });

  it("admins can run Test connection from the expanded diagnostics panel", async () => {
    mocks.isAdmin = true;
    renderAt("/mcps/configured");
    await screen.findByText("3 MCPs");
    fireEvent.click(screen.getAllByRole("button", { name: "Show details for alpha" })[0]);
    fireEvent.click(screen.getAllByRole("button", { name: "Test connection" })[0]);
    await waitFor(() => expect(mocks.testMutate).toHaveBeenCalledWith(1));
  });

  it("does not flash the read-only notice before the role resolves", async () => {
    mocks.isAdmin = false;
    mocks.roleReady = false;
    renderAt("/mcps/configured");
    await screen.findByText("3 MCPs");
    expect(screen.queryByRole("note")).not.toBeInTheDocument();
  });

  it("explains read-only access once the role resolves", async () => {
    mocks.isAdmin = false;
    mocks.roleReady = true;
    renderAt("/mcps/configured");
    await screen.findByText("3 MCPs");
    expect(screen.getByRole("note")).toHaveTextContent("Read-only access");
  });

  it("shows phase help on the table row and the mobile card", async () => {
    mocks.mcps = [mcp({ id: 1, name: "alpha", phase: "connected" })];
    renderAt("/mcps/configured");
    await screen.findByText("1 MCP");
    expect(screen.getAllByTitle("Connected and serving tools.")).toHaveLength(2);
  });
});
