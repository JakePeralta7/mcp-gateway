import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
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
import type { AuditEntry } from "../../api/types";
import { AUDIT_DEFAULT_RANGE, validateAuditSearch } from "../../lib/route-search";
import { AuditPage } from "./audit-page";

const ROW: AuditEntry = {
  id: "row-1",
  ts: 1_800_000_000,
  actor_type: "agent",
  actor_id: "agent-1",
  actor_name: null,
  operation: "tool_call",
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
  summary: "agent: tool call",
};

const mocks = vi.hoisted(() => ({
  isAdmin: true,
  auditCalls: [] as string[],
  userAuditFilters: [] as Array<Record<string, unknown>>,
}));

vi.mock("../../api/hooks", () => ({
  useAuditQuery: () => ({
    isPending: false,
    mutate: (text: string, opts?: { onSuccess?: (r: { rows: AuditEntry[] }) => void }) => {
      mocks.auditCalls.push(text);
      opts?.onSuccess?.({ rows: [ROW] });
    },
  }),
  useUserAudit: (filter: Record<string, unknown>) => {
    mocks.userAuditFilters.push(filter);
    return { data: { items: [], total: 0 }, isLoading: false, error: null, refetch: vi.fn() };
  },
  useWorkspaceRole: () => ({ isAdmin: mocks.isAdmin }),
}));

vi.mock("../../contexts/workspace-context", () => ({
  useWorkspace: () => ({ workspace: { id: 1, name: "WS" } }),
}));

vi.mock("../../api/endpoints", () => ({
  getAuditColumns: async () => ({ columns: [] }),
}));

// Monaco cannot run in jsdom; stand in a textarea with the same
// value/onChange surface the QueryEditor drives.
vi.mock("@monaco-editor/react", () => ({
  default: ({
    value,
    onChange,
    options,
  }: {
    value?: string;
    onChange?: (value: string) => void;
    options?: { ariaLabel?: string };
  }) => (
    <textarea
      aria-label={options?.ariaLabel ?? "SQL query editor"}
      value={value ?? ""}
      onChange={(event) => onChange?.(event.target.value)}
    />
  ),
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
  const auditRoute = createRoute({
    getParentRoute: () => protectedRoute,
    path: "/audit",
    validateSearch: validateAuditSearch,
    search: { middlewares: [stripSearchParams({ range: AUDIT_DEFAULT_RANGE })] },
    component: AuditPage,
  });
  const startRoute = createRoute({
    getParentRoute: () => rootRoute,
    path: "/",
    component: function StartPage() {
      const navigate = useNavigate();
      return (
        <button type="button" onClick={() => void navigate({ to: "/audit" })}>
          go-audit
        </button>
      );
    },
  });
  const router = createRouter({
    routeTree: rootRoute.addChildren([protectedRoute.addChildren([auditRoute]), startRoute]),
    history: createMemoryHistory({ initialEntries: [initialPath] }),
  });
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
}

function locationText(): string {
  return decodeURIComponent((screen.getByTestId("location").textContent ?? "").replace(/\+/g, " "));
}

const SEED_RE = /^SELECT \* FROM audit_logs WHERE ts >= \d+ ORDER BY ts DESC$/;

beforeEach(() => {
  mocks.isAdmin = true;
  mocks.auditCalls.length = 0;
  mocks.userAuditFilters.length = 0;
  localStorage.clear();
});

describe("AuditPage URL state (admin SQL view)", () => {
  it("default mount writes no params and runs the seeded 24h query once", async () => {
    renderAt("/audit");
    const editor = (await screen.findByLabelText("SQL query editor")) as HTMLTextAreaElement;
    await waitFor(() => expect(mocks.auditCalls).toHaveLength(1));
    expect(mocks.auditCalls[0]).toMatch(SEED_RE);
    expect(editor.value).toBe(mocks.auditCalls[0]);
    expect(locationText()).toBe("/audit");
    expect(screen.getByRole("button", { name: /Time range: Last 24 hours/ })).toBeInTheDocument();
  });

  it("deep-link ?range=7d&q=... restores preset and query, and executes the query", async () => {
    const q = "SELECT * FROM audit_logs WHERE severity = 'error' ORDER BY ts DESC";
    renderAt(`/audit?range=7d&q=${encodeURIComponent(q)}`);
    const editor = (await screen.findByLabelText("SQL query editor")) as HTMLTextAreaElement;
    await waitFor(() => expect(mocks.auditCalls).toHaveLength(1));
    expect(editor.value).toBe(q);
    expect(mocks.auditCalls[0]).toBe(q);
    expect(screen.getByRole("button", { name: /Time range: Last 7 days/ })).toBeInTheDocument();
  });

  it("invalid params fall back per-param without losing valid co-params", async () => {
    renderAt("/audit?range=bogus&q=SELECT%201");
    const editor = (await screen.findByLabelText("SQL query editor")) as HTMLTextAreaElement;
    await waitFor(() => expect(mocks.auditCalls).toHaveLength(1));
    expect(editor.value).toBe("SELECT 1");
    expect(screen.getByRole("button", { name: /Time range: Last 24 hours/ })).toBeInTheDocument();
  });

  it("a non-string q (JSON number) drops to the seeded query for the preset", async () => {
    renderAt("/audit?range=7d&q=123");
    const editor = (await screen.findByLabelText("SQL query editor")) as HTMLTextAreaElement;
    await waitFor(() => expect(mocks.auditCalls).toHaveLength(1));
    expect(editor.value).toMatch(SEED_RE);
    expect(screen.getByRole("button", { name: /Time range: Last 7 days/ })).toBeInTheDocument();
  });

  it("typing in the editor replaces ?q= and does not execute; Back stays put", async () => {
    renderAt("/audit");
    const editor = (await screen.findByLabelText("SQL query editor")) as HTMLTextAreaElement;
    await waitFor(() => expect(mocks.auditCalls).toHaveLength(1));

    fireEvent.change(editor, { target: { value: "SELECT 2" } });
    await waitFor(() => expect(locationText()).toContain("q=SELECT 2"));
    expect(editor.value).toBe("SELECT 2");
    expect(mocks.auditCalls).toHaveLength(1);

    fireEvent.click(screen.getByRole("button", { name: "probe-back" }));
    // Replace semantics: the keystrokes created no history entry, so Back is
    // a no-op rather than walking back through edits.
    await waitFor(() => expect(locationText()).toContain("q=SELECT 2"));
    expect(editor.value).toBe("SELECT 2");
  });

  it("preset change pushes range+q, executes, and Back/Forward re-execute the restored query", async () => {
    renderAt("/audit");
    const editor = (await screen.findByLabelText("SQL query editor")) as HTMLTextAreaElement;
    await waitFor(() => expect(mocks.auditCalls).toHaveLength(1));

    fireEvent.click(screen.getByRole("button", { name: /Time range: Last 24 hours/ }));
    fireEvent.click(await screen.findByRole("button", { name: "Last 7 days" }));
    await waitFor(() => expect(locationText()).toContain("range=7d"));
    await waitFor(() => expect(mocks.auditCalls).toHaveLength(2));
    expect(mocks.auditCalls[1]).toMatch(SEED_RE);
    expect(editor.value).toBe(mocks.auditCalls[1]);

    fireEvent.click(screen.getByRole("button", { name: "probe-back" }));
    await waitFor(() => expect(locationText()).toBe("/audit"));
    await waitFor(() => expect(mocks.auditCalls).toHaveLength(3));
    expect(mocks.auditCalls[2]).toMatch(SEED_RE);
    expect(editor.value).toBe(mocks.auditCalls[2]);
    expect(screen.getByRole("button", { name: /Time range: Last 24 hours/ })).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "probe-forward" }));
    await waitFor(() => expect(locationText()).toContain("range=7d"));
    await waitFor(() => expect(mocks.auditCalls).toHaveLength(4));
    expect(mocks.auditCalls[3]).toBe(mocks.auditCalls[1]);
  });

  it("applying a saved query writes ?q= (push) without executing; Back re-executes the prior query", async () => {
    renderAt("/audit");
    const editor = (await screen.findByLabelText("SQL query editor")) as HTMLTextAreaElement;
    await waitFor(() => expect(mocks.auditCalls).toHaveLength(1));

    fireEvent.click(await screen.findByRole("button", { name: "Errors" }));
    await waitFor(() => expect(locationText()).toContain("severity = 'error'"));
    expect(editor.value).toContain("severity = 'error'");
    // Parity with the old apply-behaviour: selecting a saved query fills the
    // editor but does not run it.
    expect(mocks.auditCalls).toHaveLength(1);

    fireEvent.click(screen.getByRole("button", { name: "probe-back" }));
    await waitFor(() => expect(locationText()).toBe("/audit"));
    await waitFor(() => expect(mocks.auditCalls).toHaveLength(2));
  });

  it("navigation from elsewhere lands on clean defaults (no range param written)", async () => {
    renderAt("/");
    fireEvent.click(await screen.findByRole("button", { name: "go-audit" }));
    await screen.findByLabelText("SQL query editor");
    await waitFor(() => expect(mocks.auditCalls).toHaveLength(1));
    expect(locationText()).toBe("/audit");
    expect(mocks.auditCalls[0]).toMatch(SEED_RE);
  });

  it("unknown params are retained by the router while the schema still applies", async () => {
    renderAt("/audit?range=7d&bogus=1");
    await screen.findByLabelText("SQL query editor");
    await waitFor(() => expect(mocks.auditCalls).toHaveLength(1));
    expect(locationText()).toContain("bogus=1");
    expect(screen.getByRole("button", { name: /Time range: Last 7 days/ })).toBeInTheDocument();
  });
});

describe("AuditPage URL state (read-only user view)", () => {
  beforeEach(() => {
    mocks.isAdmin = false;
  });

  it("deep-link ?range=7d drives the user-audit filter bounds", async () => {
    renderAt("/audit?range=7d");
    const select = await screen.findByLabelText("Time range");
    expect(select).toHaveValue("7d");
    const lastFilter = mocks.userAuditFilters[mocks.userAuditFilters.length - 1];
    expect(lastFilter?.workspace_id).toBe(1);
    expect(lastFilter?.limit).toBe(100);
    const expectedFrom = Math.floor(Date.now() / 1000) - 604_800;
    expect(Math.abs(Number(lastFilter?.ts_from) - expectedFrom)).toBeLessThan(10);
  });

  it("invalid ?range= falls back to 24h; changing the select pushes and Back restores", async () => {
    renderAt("/audit?range=bogus");
    const select = (await screen.findByLabelText("Time range")) as HTMLSelectElement;
    expect(select.value).toBe("24h");

    fireEvent.change(select, { target: { value: "30d" } });
    await waitFor(() => expect(locationText()).toContain("range=30d"));
    expect(select.value).toBe("30d");

    fireEvent.click(screen.getByRole("button", { name: "probe-back" }));
    await waitFor(() => expect(select.value).toBe("24h"));
  });
});
