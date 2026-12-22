import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  createMemoryHistory,
  createRootRoute,
  createRoute,
  createRouter,
  Outlet,
  RouterProvider,
} from "@tanstack/react-router";
import { fireEvent, render, screen } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { beforeEach, describe, expect, it } from "vitest";
import type { SessionUserOut, SpoolPendingMeta } from "../../api/types";
import { server } from "../../test/server";
import { SystemStatusCard } from "./system-status-card";

const ADMIN: SessionUserOut = {
  id: 1,
  username: "admin",
  role: "admin",
  display_name: null,
  email: null,
  created_at: "2026-01-01T00:00:00Z",
  workspaces: [],
};

const MEMBER: SessionUserOut = { ...ADMIN, id: 7, username: "member", role: "user" };

const READY = {
  status: "ready",
  checks: { database: "ok", manager: "ok", audit: "ok" },
};

function renderCard(spoolPending?: SpoolPendingMeta | null) {
  const rootRoute = createRootRoute({
    component: () => (
      <>
        <Outlet />
        <SystemStatusCard spoolPending={spoolPending} />
      </>
    ),
  });
  const auditRoute = createRoute({
    getParentRoute: () => rootRoute,
    path: "/audit",
    component: Outlet,
  });
  const router = createRouter({
    routeTree: rootRoute.addChildren([auditRoute]),
    history: createMemoryHistory({ initialEntries: ["/"] }),
  });
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  localStorage.clear();
});

describe("SystemStatusCard", () => {
  it("shows a loading skeleton then the ready legs, admin runtime and audit spool", async () => {
    server.use(
      http.get("/api/me", () => HttpResponse.json(ADMIN)),
      http.get("/readyz", () => HttpResponse.json(READY)),
      http.get("/api/health", () =>
        HttpResponse.json({
          status: "ok",
          mcps: [
            { id: 1, name: "alpha", status: "connected", error: null, tools: 3, last_seen: null },
            { id: 2, name: "beta", status: "error", error: "boom", tools: 0, last_seen: null },
          ],
        }),
      ),
    );

    renderCard({
      pending_events: 5,
      pending_bytes: 2048,
      oldest_age_seconds: 90,
    });

    expect(await screen.findByText("Ready")).toBeInTheDocument();
    expect(screen.getByText("Database")).toBeInTheDocument();
    expect(screen.getByText("MCP manager")).toBeInTheDocument();
    expect(screen.getByText("Audit writer")).toBeInTheDocument();

    expect(await screen.findByText("1 of 2")).toBeInTheDocument();
    expect(screen.getByText(/beta \(error\)/)).toBeInTheDocument();
    expect(
      screen.getByText(/^Audit spool: 5 events \(2\.0 KiB\) pending, oldest 2m\.$/),
    ).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Inspect audit" })).toHaveAttribute("href", "/audit");
  });

  it("shows a loading skeleton while readiness is still pending", async () => {
    let release: () => void = () => {};
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    server.use(
      http.get("/api/me", () => HttpResponse.json(ADMIN)),
      http.get("/readyz", async () => {
        await gate;
        return HttpResponse.json(READY);
      }),
      http.get("/api/health", () => HttpResponse.json({ status: "ok", mcps: [] })),
    );

    renderCard();

    expect(
      await screen.findByRole("status", { name: "Loading system status" }),
    ).toBeInTheDocument();
    release();
    expect(await screen.findByText("Ready")).toBeInTheDocument();
  });

  it("renders a 503 readiness payload as degraded with the leg states and reason", async () => {
    server.use(
      http.get("/api/me", () => HttpResponse.json(ADMIN)),
      http.get("/readyz", () =>
        HttpResponse.json(
          {
            status: "not_ready",
            reason: "manager_not_started",
            checks: { database: "ok", manager: "unavailable", audit: "not_configured" },
          },
          { status: 503 },
        ),
      ),
      http.get("/api/health", () => HttpResponse.json({ status: "ok", mcps: [] })),
    );

    renderCard();

    expect(await screen.findByText("Degraded")).toBeInTheDocument();
    expect(screen.getByText("The MCP manager has not started.")).toBeInTheDocument();
    expect(screen.getByText("Unavailable")).toBeInTheDocument();
    expect(screen.getByText("Not configured")).toBeInTheDocument();
  });

  it("shows an error with retry when readiness cannot be fetched, then recovers", async () => {
    let calls = 0;
    server.use(
      http.get("/api/me", () => HttpResponse.json(ADMIN)),
      http.get("/readyz", () => {
        calls += 1;
        if (calls === 1) return HttpResponse.json({ detail: "boom" }, { status: 500 });
        return HttpResponse.json(READY);
      }),
      http.get("/api/health", () => HttpResponse.json({ status: "ok", mcps: [] })),
    );

    renderCard();

    expect(
      await screen.findByText("Could not reach the gateway readiness probe."),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByText("Ready")).toBeInTheDocument();
  });

  it("does not call the admin health route for non-admins", async () => {
    let healthCalls = 0;
    server.use(
      http.get("/api/me", () => HttpResponse.json(MEMBER)),
      http.get("/readyz", () => HttpResponse.json(READY)),
      http.get("/api/health", () => {
        healthCalls += 1;
        return HttpResponse.json({ status: "ok", mcps: [] });
      }),
    );

    renderCard();

    expect(await screen.findByText("Ready")).toBeInTheDocument();
    expect(screen.queryByText(/MCP runtime/)).toBeNull();
    expect(healthCalls).toBe(0);
  });

  it("shows a health error with retry while the readiness legs stay rendered", async () => {
    let calls = 0;
    server.use(
      http.get("/api/me", () => HttpResponse.json(ADMIN)),
      http.get("/readyz", () => HttpResponse.json(READY)),
      http.get("/api/health", () => {
        calls += 1;
        if (calls === 1) return HttpResponse.json({ detail: "boom" }, { status: 500 });
        return HttpResponse.json({
          status: "ok",
          mcps: [
            { id: 1, name: "alpha", status: "connected", error: null, tools: 3, last_seen: null },
          ],
        });
      }),
    );

    renderCard();

    expect(await screen.findByText("Could not load MCP runtime state.")).toBeInTheDocument();
    expect(screen.getByText("Ready")).toBeInTheDocument();
    expect(screen.getByText("Database")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByText("1 of 1")).toBeInTheDocument();
  });

  it.each([
    ["non-object checks", { status: "not_ready", checks: null }],
    ["a missing leg", { status: "not_ready", checks: { database: "ok", manager: "ok" } }],
    [
      "an unknown leg value",
      { status: "not_ready", checks: { database: "ok", manager: "ok", audit: "bogus" } },
    ],
    ["no status", { checks: { database: "ok", manager: "ok", audit: "ok" } }],
  ])("treats a 503 with %s as an error instead of rendering it", async (_label, payload) => {
    server.use(
      http.get("/api/me", () => HttpResponse.json(ADMIN)),
      http.get("/readyz", () => HttpResponse.json(payload, { status: 503 })),
      http.get("/api/health", () => HttpResponse.json({ status: "ok", mcps: [] })),
    );

    renderCard();

    expect(
      await screen.findByText("Could not reach the gateway readiness probe."),
    ).toBeInTheDocument();
    expect(screen.queryByText("Degraded")).toBeNull();
  });
});
