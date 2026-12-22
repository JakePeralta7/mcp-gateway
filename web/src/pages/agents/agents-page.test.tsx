import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  createMemoryHistory,
  createRootRoute,
  createRoute,
  createRouter,
  Outlet,
  RouterProvider,
} from "@tanstack/react-router";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { beforeEach, describe, expect, it } from "vitest";
import type { AgentOut, PolicyOut, SessionUserOut } from "../../api/types";
import { WorkspaceProvider } from "../../contexts/workspace-context";
import { server } from "../../test/server";
import { AgentsPage } from "./agents-page";

// jsdom has no ResizeObserver, which the Radix Switch in the agent form
// measures with on mount; a no-op stub keeps the dialog renderable here.
class ResizeObserverStub {
  observe() {}
  unobserve() {}
  disconnect() {}
}
globalThis.ResizeObserver = ResizeObserverStub as unknown as typeof ResizeObserver;

const WORKSPACE = {
  id: 1,
  name: "WS One",
  slug: "ws-one",
  description: null,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
};

const POLICY: PolicyOut = {
  id: 2,
  name: "allow-reads",
  description: "Read only",
  permissions: [],
  allowed_ips: [],
  agents: [],
  hitl_webhook_url: null,
  workspace_id: 1,
  created_at: "2026-01-01T00:00:00Z",
} as PolicyOut;

const AGENT: AgentOut = {
  id: 1,
  name: "my-agent",
  key_prefix: "mcpk_abc",
  workspace_id: 1,
  enabled: true,
  created_at: "2026-01-01T00:00:00Z",
  auth_type: "api_key",
  tool_exposure_mode: null,
  policies: [POLICY],
  mcp_url: "/mcp/guid-1",
  oidc_subject: null,
  owner_user_id: 1,
  owner_username: "admin",
  last_seen_at: null,
  guid: "guid-1",
  days_until_expiry: null,
  age_days: 1,
  rotation_due: false,
  rotation_reasons: [],
  revoked_at: null,
};

const ADMIN: SessionUserOut = {
  id: 1,
  username: "admin",
  role: "admin",
  display_name: null,
  email: null,
  created_at: "2026-01-01T00:00:00Z",
  workspaces: [],
};

const MEMBER: SessionUserOut = {
  ...ADMIN,
  id: 7,
  username: "member",
  role: "user",
  workspaces: [
    { workspace_id: 1, workspace_name: "WS One", workspace_slug: "ws-one", role: "admin" },
  ],
};

function renderAgents() {
  const rootRoute = createRootRoute({ component: () => <Outlet /> });
  const protectedRoute = createRoute({
    getParentRoute: () => rootRoute,
    id: "protected",
    component: Outlet,
  });
  const agentsRoute = createRoute({
    getParentRoute: () => protectedRoute,
    path: "/agents",
    component: AgentsPage,
  });
  const policiesRoute = createRoute({
    getParentRoute: () => protectedRoute,
    path: "/policies",
    component: Outlet,
  });
  const configuredRoute = createRoute({
    getParentRoute: () => protectedRoute,
    path: "/mcps/configured",
    component: Outlet,
  });
  const workspacesRoute = createRoute({
    getParentRoute: () => protectedRoute,
    path: "/workspaces",
    component: Outlet,
  });
  const router = createRouter({
    routeTree: rootRoute.addChildren([
      protectedRoute.addChildren([agentsRoute, policiesRoute, configuredRoute, workspacesRoute]),
    ]),
    history: createMemoryHistory({ initialEntries: ["/agents"] }),
  });
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={queryClient}>
      <WorkspaceProvider>
        <RouterProvider router={router} />
      </WorkspaceProvider>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  localStorage.clear();
  // The (closed) create dialog still mounts useUsers for admins.
  server.use(http.get("/api/admin/users", () => HttpResponse.json([])));
});

describe("AgentsPage effective-tools preview", () => {
  it("superadmin sees the row action and the dialog groups namespaced tools by MCP", async () => {
    server.use(
      http.get("/api/me", () => HttpResponse.json(ADMIN)),
      http.get("/api/admin/workspaces", () => HttpResponse.json([WORKSPACE])),
      http.get("/api/admin/agents", () => HttpResponse.json([AGENT])),
      http.get("/api/admin/agents/:id/tools", () =>
        HttpResponse.json([
          {
            mcp_id: 5,
            mcp_name: "everything",
            tools: ["ws-one__everything__search", "ws-one__everything__fetch"],
          },
          { mcp_id: 6, mcp_name: "empty-mcp", tools: [] },
        ]),
      ),
    );

    renderAgents();

    const [policyLink] = await screen.findAllByRole("link", { name: "Open policy allow-reads" });
    expect(policyLink).toHaveAttribute("href", "/policies?policy=2");

    fireEvent.click(
      (await screen.findAllByRole("button", { name: "Preview tools for my-agent" }))[0],
    );

    expect(await screen.findByText("Effective tools for my-agent")).toBeInTheDocument();
    expect(await screen.findByText("ws-one__everything__search")).toBeInTheDocument();
    expect(screen.getByText("ws-one__everything__fetch")).toBeInTheDocument();
    const mcpLink = screen.getByRole("link", { name: "everything" });
    expect(mcpLink).toHaveAttribute("href", "/mcps/configured?q=everything");
    expect(screen.getByText("No allowed tools on this MCP.")).toBeInTheDocument();
  });

  it("edit dialog shows assigned policies read-only with a policy editor link", async () => {
    server.use(
      http.get("/api/me", () => HttpResponse.json(ADMIN)),
      http.get("/api/admin/workspaces", () => HttpResponse.json([WORKSPACE])),
      http.get("/api/admin/agents", () => HttpResponse.json([AGENT])),
    );

    renderAgents();
    fireEvent.click((await screen.findAllByRole("button", { name: "Edit my-agent" }))[0]);

    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("Policies")).toBeInTheDocument();
    expect(within(dialog).getByRole("link", { name: "allow-reads" })).toHaveAttribute(
      "href",
      "/policies?policy=2",
    );
    expect(within(dialog).getByText(/Read-only here/)).toBeInTheDocument();
  });

  it("post-create API key dialog points to Policies as the next step", async () => {
    server.use(
      http.get("/api/me", () => HttpResponse.json(ADMIN)),
      http.get("/api/admin/workspaces", () => HttpResponse.json([WORKSPACE])),
      http.get("/api/admin/agents", () => HttpResponse.json([AGENT])),
      http.post("/api/admin/agents", () =>
        HttpResponse.json({ ...AGENT, name: "new-agent", api_key: "mcpk_new" }),
      ),
    );

    renderAgents();
    fireEvent.click(await screen.findByRole("button", { name: "Add agent" }));
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "new-agent" } });
    fireEvent.click(screen.getByRole("button", { name: "Create agent" }));

    expect(await screen.findByText("Next step: give new-agent access")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Policies" })).toHaveAttribute("href", "/policies");
  });

  it("shows the empty state when the agent has no effective tools", async () => {
    server.use(
      http.get("/api/me", () => HttpResponse.json(ADMIN)),
      http.get("/api/admin/workspaces", () => HttpResponse.json([WORKSPACE])),
      http.get("/api/admin/agents", () => HttpResponse.json([AGENT])),
      http.get("/api/admin/agents/:id/tools", () => HttpResponse.json([])),
    );

    renderAgents();
    fireEvent.click(
      (await screen.findAllByRole("button", { name: "Preview tools for my-agent" }))[0],
    );

    expect(await screen.findByText("No effective tools")).toBeInTheDocument();
  });

  it("shows the error state with retry when the preview request fails", async () => {
    let calls = 0;
    server.use(
      http.get("/api/me", () => HttpResponse.json(ADMIN)),
      http.get("/api/admin/workspaces", () => HttpResponse.json([WORKSPACE])),
      http.get("/api/admin/agents", () => HttpResponse.json([AGENT])),
      http.get("/api/admin/agents/:id/tools", () => {
        calls += 1;
        if (calls === 1) {
          return HttpResponse.json({ detail: "preview failed" }, { status: 500 });
        }
        return HttpResponse.json([{ mcp_id: 5, mcp_name: "everything", tools: ["tool-a"] }]);
      }),
    );

    renderAgents();
    fireEvent.click(
      (await screen.findAllByRole("button", { name: "Preview tools for my-agent" }))[0],
    );

    expect(await screen.findByText("Could not load effective tools")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("tool-a")).toBeInTheDocument();
  });

  it("keeps the full policy name as the chip's accessible name when the label truncates", async () => {
    const longPolicy = { ...POLICY, id: 9, name: "allow-reads-and-writes-to-everything" };
    server.use(
      http.get("/api/me", () => HttpResponse.json(ADMIN)),
      http.get("/api/admin/workspaces", () => HttpResponse.json([WORKSPACE])),
      http.get("/api/admin/agents", () =>
        HttpResponse.json([{ ...AGENT, policies: [longPolicy] }]),
      ),
    );

    renderAgents();

    const [chip] = await screen.findAllByRole("link", {
      name: `Open policy ${longPolicy.name}`,
    });
    expect(chip).toHaveAttribute("href", "/policies?policy=9");
    expect(chip.textContent).toBe("allow-reads-and-wr...");
  });

  it("tells workspace admins to ask a superadmin instead of the policy editor", async () => {
    server.use(
      http.get("/api/me", () => HttpResponse.json(MEMBER)),
      http.get("/api/workspaces", () => HttpResponse.json([WORKSPACE])),
      http.get("/api/workspaces/:id/agents", () => HttpResponse.json([])),
      http.post("/api/user/agents", () =>
        HttpResponse.json({ ...AGENT, name: "new-agent", api_key: "mcpk_new" }),
      ),
    );

    renderAgents();
    fireEvent.click(await screen.findByRole("button", { name: "Add agent" }));
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "new-agent" } });
    fireEvent.click(screen.getByRole("button", { name: "Create agent" }));

    expect(await screen.findByText("Next step: give new-agent access")).toBeInTheDocument();
    expect(screen.getByText(/Ask a superadmin to assign a policy/)).toBeInTheDocument();
    expect(screen.queryByText("Preview tools")).toBeNull();
  });

  it("shows a 403 in the preview dialog and recovers on retry", async () => {
    let calls = 0;
    server.use(
      http.get("/api/me", () => HttpResponse.json(ADMIN)),
      http.get("/api/admin/workspaces", () => HttpResponse.json([WORKSPACE])),
      http.get("/api/admin/agents", () => HttpResponse.json([AGENT])),
      http.get("/api/admin/agents/:id/tools", () => {
        calls += 1;
        if (calls === 1) {
          return HttpResponse.json({ detail: "Admin access required" }, { status: 403 });
        }
        return HttpResponse.json([{ mcp_id: 5, mcp_name: "everything", tools: ["tool-a"] }]);
      }),
    );

    renderAgents();
    fireEvent.click(
      (await screen.findAllByRole("button", { name: "Preview tools for my-agent" }))[0],
    );

    expect(await screen.findByText("Could not load effective tools")).toBeInTheDocument();
    expect(screen.getByText("You don't have permission to do that.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("tool-a")).toBeInTheDocument();
  });

  it("workspace admins do not get the superadmin-only preview action", async () => {
    server.use(
      http.get("/api/me", () => HttpResponse.json(MEMBER)),
      http.get("/api/workspaces", () => HttpResponse.json([WORKSPACE])),
      http.get("/api/workspaces/:id/agents", () => HttpResponse.json([AGENT])),
    );

    renderAgents();

    expect((await screen.findAllByText("my-agent")).length).toBeGreaterThan(0);
    expect(screen.queryByRole("button", { name: "Preview tools for my-agent" })).toBeNull();
  });
});
