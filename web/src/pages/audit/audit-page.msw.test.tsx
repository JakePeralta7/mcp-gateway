import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  createMemoryHistory,
  createRootRoute,
  createRoute,
  createRouter,
  Outlet,
  RouterProvider,
  stripSearchParams,
} from "@tanstack/react-router";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { beforeEach, describe, expect, it } from "vitest";
import type { AuditEntry } from "../../api/types";
import { WorkspaceProvider } from "../../contexts/workspace-context";
import { AUDIT_DEFAULT_RANGE, validateAuditSearch } from "../../lib/route-search";
import { server } from "../../test/server";
import { AuditPage } from "./audit-page";

const ME = {
  id: 7,
  username: "member",
  role: "user" as const,
  display_name: null,
  email: null,
  created_at: "2026-01-01T00:00:00Z",
  workspaces: [],
};

const WORKSPACES = [
  {
    id: 1,
    name: "WS One",
    slug: "ws-one",
    description: null,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
  },
  {
    id: 2,
    name: "WS Two",
    slug: "ws-two",
    description: null,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
  },
];

function makeRow(id: string, operation: string): AuditEntry {
  return {
    id,
    ts: 1_800_000_000,
    actor_type: "agent",
    actor_id: "agent-1",
    actor_name: null,
    operation,
    dataset: "tool_activity",
    category: "tool",
    action: "call",
    status: "ok",
    severity: "info",
    reason: null,
    details: null,
    mcp_id: 1,
    mcp_name: "everything",
    tool: "search",
    object_type: "",
    object_id: null,
    object_name: null,
    duration_ms: 12,
    ip: null,
    user_agent: null,
    workspace_id: 1,
    summary: `agent: ${operation}`,
  };
}

function auditResponse(items: AuditEntry[], total: number) {
  return { items, total, status_counts: {} };
}

function renderAudit(initialPath = "/audit") {
  const rootRoute = createRootRoute({ component: () => <Outlet /> });
  const protectedRoute = createRoute({
    getParentRoute: () => rootRoute,
    id: "protected",
    component: Outlet,
  });
  const auditRoute = createRoute({
    getParentRoute: () => protectedRoute,
    path: "/audit",
    validateSearch: validateAuditSearch,
    search: { middlewares: [stripSearchParams({ range: AUDIT_DEFAULT_RANGE })] },
    component: AuditPage,
  });
  const workspacesRoute = createRoute({
    getParentRoute: () => protectedRoute,
    path: "/workspaces",
    component: Outlet,
  });
  const configuredRoute = createRoute({
    getParentRoute: () => protectedRoute,
    path: "/mcps/configured",
    component: Outlet,
  });
  const docsLayoutRoute = createRoute({
    getParentRoute: () => rootRoute,
    path: "/docs",
    component: Outlet,
  });
  const docsPageRoute = createRoute({
    getParentRoute: () => docsLayoutRoute,
    path: "$",
    component: Outlet,
  });
  const router = createRouter({
    routeTree: rootRoute.addChildren([
      docsLayoutRoute.addChildren([docsPageRoute]),
      protectedRoute.addChildren([auditRoute, workspacesRoute, configuredRoute]),
    ]),
    history: createMemoryHistory({ initialEntries: [initialPath] }),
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

const auditUrls: string[] = [];

beforeEach(() => {
  localStorage.clear();
  auditUrls.length = 0;
  server.use(
    http.get("/api/me", () => HttpResponse.json(ME)),
    http.get("/api/workspaces", () => HttpResponse.json(WORKSPACES)),
    http.get("/api/workspaces/:id/mcps", () => HttpResponse.json([])),
  );
});

describe("AuditPage read-only user view over MSW", () => {
  it("switches workspace in place and refetches that workspace's audit", async () => {
    server.use(
      http.get("/api/workspaces/:id/audit", ({ request, params }) => {
        auditUrls.push(request.url);
        const id = Number(params.id);
        return HttpResponse.json(
          auditResponse([makeRow(`row-${id}`, id === 1 ? "op_one" : "op_two")], 1),
        );
      }),
    );

    renderAudit();
    expect(await screen.findByText("Read-only audit events for WS One")).toBeInTheDocument();
    expect(await screen.findByText("op_one")).toBeInTheDocument();
    expect(screen.getByLabelText("Workspace")).toHaveValue("1");

    fireEvent.change(screen.getByLabelText("Workspace"), { target: { value: "2" } });

    expect(await screen.findByText("Read-only audit events for WS Two")).toBeInTheDocument();
    expect(await screen.findByText("op_two")).toBeInTheDocument();
    expect(auditUrls.some((url) => url.includes("/api/workspaces/2/audit"))).toBe(true);
  });

  it("sends URL filters as listUserAudit params and clears them on reset", async () => {
    server.use(
      http.get("/api/workspaces/:id/audit", ({ request }) => {
        auditUrls.push(request.url);
        return HttpResponse.json(auditResponse([], 0));
      }),
    );

    renderAudit();
    await screen.findByLabelText("Status");

    fireEvent.change(screen.getByLabelText("Status"), { target: { value: "error" } });
    await waitFor(() => expect(auditUrls.at(-1)).toContain("status=error"));

    fireEvent.change(screen.getByLabelText("Operation"), {
      target: { value: "tool_call" },
    });
    await waitFor(() => expect(auditUrls.at(-1)).toContain("operation=tool_call"));
    expect(auditUrls.at(-1)).toContain("status=error");

    fireEvent.change(screen.getByLabelText("Category"), { target: { value: "tool" } });
    await waitFor(() => expect(auditUrls.at(-1)).toContain("category=tool"));

    fireEvent.click(screen.getByRole("button", { name: "Reset filters" }));
    await waitFor(() => {
      expect(auditUrls.at(-1)).not.toContain("status=error");
      expect(auditUrls.at(-1)).not.toContain("operation=tool_call");
      expect(auditUrls.at(-1)).not.toContain("category=tool");
    });
  });

  it("loads the next offset, de-duplicates overlapping rows and stops at total", async () => {
    const row1 = makeRow("row-1", "op_one");
    const row2 = makeRow("row-2", "op_two");
    const row3 = makeRow("row-3", "op_three");
    server.use(
      http.get("/api/workspaces/:id/audit", ({ request }) => {
        auditUrls.push(request.url);
        const offset = Number(new URL(request.url).searchParams.get("offset") ?? "0");
        return HttpResponse.json(
          offset === 0 ? auditResponse([row1, row2], 3) : auditResponse([row2, row3], 3),
        );
      }),
    );

    renderAudit();
    expect(await screen.findByText("op_two")).toBeInTheDocument();
    expect(screen.queryByText("op_three")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Load more" }));

    expect(await screen.findByText("op_three")).toBeInTheDocument();
    expect(screen.getAllByText("op_two")).toHaveLength(1);
    expect(screen.getByText("Showing 3 of 3 matching events.")).toBeInTheDocument();
    await waitFor(() =>
      expect(screen.queryByRole("button", { name: "Load more" })).not.toBeInTheDocument(),
    );
  });

  it("drops the previous workspace's rows and export while the next page loads", async () => {
    let release!: () => void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    server.use(
      http.get("/api/workspaces/:id/audit", async ({ params }) => {
        const id = Number(params.id);
        if (id === 2) await gate;
        return HttpResponse.json(
          auditResponse([makeRow(`row-${id}`, id === 1 ? "op_one" : "op_two")], 1),
        );
      }),
    );

    renderAudit();
    expect(await screen.findByText("op_one")).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("Workspace"), { target: { value: "2" } });
    expect(await screen.findByText("Read-only audit events for WS Two")).toBeInTheDocument();

    // No placeholder data: the old workspace's row must disappear at once,
    // and export must stay disabled until the new first page lands.
    await waitFor(() => expect(screen.queryByText("op_one")).not.toBeInTheDocument());
    expect(screen.getByRole("button", { name: "Export 0 rows as CSV" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Export 0 rows as JSON" })).toBeDisabled();

    await act(async () => {
      release();
    });
    expect(await screen.findByText("op_two")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Export 1 rows as CSV" })).toBeEnabled();
  });

  it("coalesces keystrokes in a free-text filter into one request", async () => {
    server.use(
      http.get("/api/workspaces/:id/audit", ({ request }) => {
        auditUrls.push(request.url);
        return HttpResponse.json(auditResponse([], 0));
      }),
    );

    renderAudit();
    await screen.findByLabelText("Operation");
    await waitFor(() => expect(auditUrls).toHaveLength(1));

    const input = screen.getByLabelText("Operation");
    fireEvent.change(input, { target: { value: "t" } });
    fireEvent.change(input, { target: { value: "to" } });
    fireEvent.change(input, { target: { value: "tool" } });

    await waitFor(
      () => expect(auditUrls.some((url) => url.includes("operation=tool"))).toBe(true),
      { timeout: 2000 },
    );
    expect(auditUrls.filter((url) => url.includes("operation="))).toHaveLength(1);
  });
});
