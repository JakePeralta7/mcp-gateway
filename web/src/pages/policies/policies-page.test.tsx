import { expectNoSeriousAxeViolations } from "@jakeperalta7/ui-components/test/axe";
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
import type { PolicyOut } from "../../api/types";
import { validateConfiguredMcpSearch, validatePolicySearch } from "../../lib/route-search";
import { PoliciesPage } from "./policies-page";

function policy(overrides: Partial<PolicyOut>): PolicyOut {
  return {
    id: 1,
    name: "allow-reads",
    description: "Read only access",
    permissions: [],
    allowed_ips: [],
    agents: [],
    hitl_webhook_url: null,
    ...overrides,
  } as PolicyOut;
}

const mocks = vi.hoisted(() => ({
  policies: [] as PolicyOut[],
}));

vi.mock("../../contexts/workspace-context", () => ({
  useWorkspace: () => ({ workspace: { id: 1, name: "WS" } }),
}));

vi.mock("../../api/hooks", () => ({
  useWorkspaceRole: () => ({ isAdmin: false }),
  usePolicies: () => ({
    data: mocks.policies,
    isLoading: false,
    isError: false,
    error: null,
    refetch: vi.fn(),
  }),
  useDeletePolicy: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useAgents: () => ({ data: [], isLoading: false }),
  useMcps: () => ({ data: [], isLoading: false }),
  useCreatePolicy: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useUpdatePolicy: () => ({ mutateAsync: vi.fn(), isPending: false }),
}));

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
  const policiesRoute = createRoute({
    getParentRoute: () => protectedRoute,
    path: "/policies",
    validateSearch: validatePolicySearch,
    component: PoliciesPage,
  });
  const startRoute = createRoute({
    getParentRoute: () => rootRoute,
    path: "/",
    component: function StartPage() {
      const navigate = useNavigate();
      return (
        <button type="button" onClick={() => void navigate({ to: "/policies" })}>
          go-policies
        </button>
      );
    },
  });
  const configuredRoute = createRoute({
    getParentRoute: () => protectedRoute,
    path: "/mcps/configured",
    validateSearch: validateConfiguredMcpSearch,
    search: {
      middlewares: [stripSearchParams({ health: "all", enabled: "all", sort: "attention" })],
    },
    component: () => <div>configured-stub</div>,
  });
  const agentsRoute = createRoute({
    getParentRoute: () => protectedRoute,
    path: "/agents",
    component: () => <div>agents-stub</div>,
  });
  const router = createRouter({
    routeTree: rootRoute.addChildren([
      protectedRoute.addChildren([policiesRoute, configuredRoute, agentsRoute]),
      startRoute,
    ]),
    history: createMemoryHistory({ initialEntries: [initialPath] }),
  });
  return render(<RouterProvider router={router} />);
}

function locationText(): string {
  return screen.getByTestId("location").textContent ?? "";
}

beforeEach(() => {
  vi.clearAllMocks();
  mocks.policies = [
    policy({
      id: 1,
      name: "allow-reads",
      description: "Read only access",
      permissions: [
        {
          id: 11,
          mcp_id: 5,
          mcp_name: "filesystem",
          tool_name: null,
          tool_class: "read",
          requires_hitl: true,
        },
      ],
      agents: [{ id: 3, name: "agent-1", enabled: true }],
    }),
    policy({ id: 2, name: "allow-writes", description: "Write access with HITL" }),
  ];
});

describe("PoliciesPage URL state", () => {
  it("default mount writes no params and shows the placeholder", async () => {
    renderAt("/policies");
    expect(await screen.findByText("Select a policy")).toBeInTheDocument();
    expect(locationText()).toBe("/policies");
  });

  it("deep-link ?policy=2 opens that policy's detail", async () => {
    renderAt("/policies?policy=2");
    expect(await screen.findByText("Tool Permissions")).toBeInTheDocument();
    expect(screen.queryByText("Select a policy")).not.toBeInTheDocument();
    expect(locationText()).toContain("policy=2");
  });

  it("syntactically invalid ids fall back to no selection and are dropped from the URL", async () => {
    // The validator overrides these with undefined; the router's default
    // serialisation then omits them (unknown params, by contrast, are
    // retained — see the audit tests).
    for (const bad of ["policy=abc", "policy=-3", "policy=0", "policy=2.5"]) {
      const { unmount } = renderAt(`/policies?${bad}`);
      expect(await screen.findByText("Select a policy")).toBeInTheDocument();
      expect(locationText()).toBe("/policies");
      unmount();
    }
  });

  it("a well-formed but unknown id falls back to no selection and stays in the URL", async () => {
    renderAt("/policies?policy=999");
    expect(await screen.findByText("Select a policy")).toBeInTheDocument();
    expect(locationText()).toContain("policy=999");
  });

  it("selecting a policy pushes ?policy=; Back/Forward restore the detail", async () => {
    renderAt("/policies");
    await screen.findByText("Select a policy");

    fireEvent.click(screen.getByRole("button", { name: /allow-writes/ }));
    await waitFor(() => expect(locationText()).toContain("policy=2"));
    expect(await screen.findByText("Tool Permissions")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "probe-back" }));
    await waitFor(() => expect(locationText()).toBe("/policies"));
    expect(await screen.findByText("Select a policy")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "probe-forward" }));
    await waitFor(() => expect(locationText()).toContain("policy=2"));
    expect(await screen.findByText("Tool Permissions")).toBeInTheDocument();
  });

  it("navigation from elsewhere lands on clean defaults", async () => {
    renderAt("/");
    fireEvent.click(await screen.findByRole("button", { name: "go-policies" }));
    expect(await screen.findByText("Select a policy")).toBeInTheDocument();
    expect(locationText()).toBe("/policies");
  });

  it("links an MCP name to the configured MCP view with a q prefilter", async () => {
    renderAt("/policies?policy=1");
    fireEvent.click(await screen.findByRole("link", { name: "filesystem" }));
    await waitFor(() => expect(locationText()).toBe("/mcps/configured?q=filesystem"));
  });

  it("links assigned agent chips to the agents page", async () => {
    renderAt("/policies?policy=1");
    fireEvent.click(await screen.findByRole("link", { name: /agent-1/ }));
    await waitFor(() => expect(locationText()).toBe("/agents"));
  });

  it("has no serious axe violations on the list and an open detail", async () => {
    renderAt("/policies?policy=1");
    await screen.findByText("Tool Permissions");
    await expectNoSeriousAxeViolations(document.body);
  });
});
