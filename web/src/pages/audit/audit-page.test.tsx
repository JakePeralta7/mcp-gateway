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

type MockSpool = { pending_events: number; pending_bytes: number; oldest_age_seconds: number };

interface MockAuditPage {
  items: AuditEntry[];
  total: number;
  status_counts: Record<string, number>;
  spool_pending?: MockSpool | null;
}

const mocks = vi.hoisted(() => ({
  isAdmin: true,
  auditCalls: [] as string[],
  userAuditFilters: [] as Array<Record<string, unknown>>,
  sqlSpool: null as MockSpool | null,
  sqlError: null as Error | null,
  userAuditPages: [] as MockAuditPage[],
  userAuditError: null as Error | null,
  hasNextPage: false,
  fetchNextPage: vi.fn(),
  setWorkspace: vi.fn(),
  workspacesLoading: false,
  workspace: { id: 1, name: "WS" } as { id: number; name: string } | null,
  workspaces: [
    { id: 1, name: "WS" },
    { id: 2, name: "WS2" },
  ],
  mcps: [] as Array<{ id: number; name: string }>,
}));

vi.mock("../../api/hooks", () => ({
  useAuditQuery: () => ({
    isPending: false,
    mutate: (
      text: string,
      opts?: {
        onSuccess?: (r: { rows: AuditEntry[]; spool_pending?: MockSpool | null }) => void;
        onError?: (error: Error) => void;
      },
    ) => {
      mocks.auditCalls.push(text);
      if (mocks.sqlError) {
        opts?.onError?.(mocks.sqlError);
        return;
      }
      opts?.onSuccess?.({ rows: [ROW], spool_pending: mocks.sqlSpool });
    },
  }),
  useUserAuditInfinite: (filter: Record<string, unknown>) => {
    mocks.userAuditFilters.push(filter);
    return {
      data: mocks.userAuditPages.length ? { pages: mocks.userAuditPages } : undefined,
      isLoading: false,
      error: mocks.userAuditError,
      refetch: vi.fn(),
      hasNextPage: mocks.hasNextPage,
      isFetchingNextPage: false,
      fetchNextPage: mocks.fetchNextPage,
    };
  },
  useMcps: () => ({ data: mocks.mcps }),
  useWorkspaceRole: () => ({ isAdmin: mocks.isAdmin }),
}));

vi.mock("../../contexts/workspace-context", () => ({
  useWorkspace: () => ({
    workspace: mocks.workspace,
    workspaces: mocks.workspaces,
    setWorkspace: mocks.setWorkspace,
    isLoading: mocks.workspacesLoading,
  }),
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
    routeTree: rootRoute.addChildren([
      docsLayoutRoute.addChildren([docsPageRoute]),
      protectedRoute.addChildren([auditRoute, workspacesRoute, configuredRoute]),
      startRoute,
    ]),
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
  mocks.sqlSpool = null;
  mocks.sqlError = null;
  mocks.userAuditPages = [];
  mocks.userAuditError = null;
  mocks.hasNextPage = false;
  mocks.fetchNextPage.mockClear();
  mocks.setWorkspace.mockClear();
  mocks.workspacesLoading = false;
  mocks.workspace = { id: 1, name: "WS" };
  mocks.workspaces = [
    { id: 1, name: "WS" },
    { id: 2, name: "WS2" },
  ];
  mocks.mcps = [];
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

describe("AuditPage spool-pending visibility", () => {
  it("shows spool metadata on admin SQL results", async () => {
    mocks.sqlSpool = { pending_events: 12, pending_bytes: 2048, oldest_age_seconds: 90 };
    renderAt("/audit");
    expect(
      await screen.findByText("Some audit events are waiting to be written"),
    ).toBeInTheDocument();
    expect(screen.getByText(/12 events/)).toBeInTheDocument();
    expect(screen.getByText(/2.0 KiB/)).toBeInTheDocument();
    expect(screen.getByText(/1m 30s/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Audit spool and alerting docs" })).toHaveAttribute(
      "href",
      "/docs/operations/observability",
    );
  });

  it("hides spool metadata when the response has none", async () => {
    renderAt("/audit");
    await waitFor(() => expect(mocks.auditCalls).toHaveLength(1));
    expect(
      screen.queryByText("Some audit events are waiting to be written"),
    ).not.toBeInTheDocument();
  });

  it("does not mask a 503 SQL error with spool metadata", async () => {
    mocks.sqlSpool = { pending_events: 1, pending_bytes: 1, oldest_age_seconds: 1 };
    mocks.sqlError = new Error("503 Service Unavailable");
    renderAt("/audit");
    expect(await screen.findByText("Could not load audit results")).toBeInTheDocument();
    expect(
      screen.queryByText("Some audit events are waiting to be written"),
    ).not.toBeInTheDocument();
  });

  it("explains zero spool metadata as a degraded writer instead of hiding it", async () => {
    // The backend returns metadata with pending_events: 0 when the writer is
    // degraded and the spool is empty; that is a real unhealthy state, not a
    // reason to render "0 events (0 B) ... oldest is 0s old".
    mocks.sqlSpool = { pending_events: 0, pending_bytes: 0, oldest_age_seconds: 0 };
    renderAt("/audit");
    expect(await screen.findByText("Audit writer is degraded")).toBeInTheDocument();
    expect(screen.getByText(/Nothing is buffered in the audit spool/)).toBeInTheDocument();
    expect(screen.queryByText(/0 events/)).not.toBeInTheDocument();
    expect(screen.queryByText(/0s old/)).not.toBeInTheDocument();
  });
});

describe("AuditPage result rows", () => {
  it("links an MCP name to the configured MCPs search", async () => {
    renderAt("/audit");
    await waitFor(() => expect(mocks.auditCalls).toHaveLength(1));
    fireEvent.click(await screen.findByRole("button", { name: "Expand details for tool_call" }));
    expect(await screen.findByRole("link", { name: "everything" })).toHaveAttribute(
      "href",
      "/mcps/configured?q=everything",
    );
  });
});

describe("AuditPage read-only user view (workspace, filters, paging)", () => {
  beforeEach(() => {
    mocks.isAdmin = false;
  });

  it("shows the selected workspace and changes it through the selector", async () => {
    renderAt("/audit");
    const select = await screen.findByLabelText("Workspace");
    expect(select).toHaveValue("1");
    fireEvent.change(select, { target: { value: "2" } });
    expect(mocks.setWorkspace).toHaveBeenCalledWith(2);
  });

  it("passes URL filters to the user audit query and resets them", async () => {
    renderAt(
      "/audit?status=error&operation=tool_call&severity=warning&mcp=3&tool=search&dataset=tool_activity&action=call",
    );
    await screen.findByLabelText("Status");
    expect(mocks.userAuditFilters.at(-1)).toMatchObject({
      workspace_id: 1,
      status: "error",
      operation: "tool_call",
      severity: "warning",
      mcp_id: 3,
      tool: "search",
      dataset: "tool_activity",
      action: "call",
    });

    fireEvent.change(screen.getByLabelText("Status"), { target: { value: "denied" } });
    await waitFor(() => expect(locationText()).toContain("status=denied"));

    fireEvent.click(screen.getByRole("button", { name: "Reset filters" }));
    await waitFor(() => expect(locationText()).not.toContain("status="));
    await waitFor(() => expect(mocks.userAuditFilters.at(-1)?.status).toBeUndefined());
  });

  it("renders load more, de-duplicates rows across pages and shows the total", async () => {
    const second = { ...ROW, id: "row-2", operation: "tool_call_2" };
    const third = { ...ROW, id: "row-3", operation: "tool_call_3" };
    mocks.hasNextPage = true;
    mocks.userAuditPages = [
      { items: [ROW, second], total: 3, status_counts: {} },
      { items: [second, third], total: 3, status_counts: {} },
    ];
    renderAt("/audit");

    expect(await screen.findByText("tool_call_3")).toBeInTheDocument();
    expect(screen.getAllByText("tool_call_2")).toHaveLength(1);
    expect(screen.getByText("Showing 3 of 3 matching events.")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Load more" }));
    expect(mocks.fetchNextPage).toHaveBeenCalledTimes(1);
  });

  it("shows spool metadata from the user audit response", async () => {
    mocks.userAuditPages = [
      {
        items: [],
        total: 0,
        status_counts: {},
        spool_pending: { pending_events: 2, pending_bytes: 1024, oldest_age_seconds: 30 },
      },
    ];
    renderAt("/audit");
    expect(
      await screen.findByText("Some audit events are waiting to be written"),
    ).toBeInTheDocument();
    expect(screen.getByText(/2 events/)).toBeInTheDocument();
    expect(screen.getByText(/1.0 KiB/)).toBeInTheDocument();
  });

  it("keeps the 503 error state instead of the spool banner", async () => {
    mocks.userAuditError = new Error("503 Service Unavailable");
    mocks.userAuditPages = [
      {
        items: [],
        total: 0,
        status_counts: {},
        spool_pending: { pending_events: 1, pending_bytes: 1, oldest_age_seconds: 1 },
      },
    ];
    renderAt("/audit");
    expect(await screen.findByText("Could not load audit results")).toBeInTheDocument();
    expect(
      screen.queryByText("Some audit events are waiting to be written"),
    ).not.toBeInTheDocument();
  });

  it("maps the category filter to listUserAudit", async () => {
    renderAt("/audit?category=tool");
    await screen.findByLabelText("Category");
    expect(mocks.userAuditFilters.at(-1)).toMatchObject({
      workspace_id: 1,
      category: "tool",
    });
  });

  it("keeps out-of-vocabulary URL filter values selectable", async () => {
    mocks.mcps = [{ id: 3, name: "three" }];
    renderAt("/audit?status=future&severity=critical&mcp=99");
    const status = (await screen.findByLabelText("Status")) as HTMLSelectElement;
    expect(status.value).toBe("future");
    expect(screen.getByRole("option", { name: "future" })).toBeInTheDocument();
    expect((screen.getByLabelText("Severity") as HTMLSelectElement).value).toBe("critical");
    const mcp = screen.getByLabelText("MCP") as HTMLSelectElement;
    expect(mcp.value).toBe("99");
    expect(screen.getByRole("option", { name: "MCP #99" })).toBeInTheDocument();
  });

  it("clears a workspace-specific MCP filter when the workspace changes", async () => {
    renderAt("/audit?mcp=3");
    const workspace = await screen.findByLabelText("Workspace");
    expect(locationText()).toContain("mcp=3");
    fireEvent.change(workspace, { target: { value: "2" } });
    expect(mocks.setWorkspace).toHaveBeenCalledWith(2);
    await waitFor(() => expect(locationText()).not.toContain("mcp="));
  });

  it("disables the workspace select and links to Access when there is no membership", async () => {
    mocks.workspaces = [];
    mocks.workspace = null;
    renderAt("/audit");
    const select = await screen.findByLabelText("Workspace");
    expect(select).toBeDisabled();
    expect(screen.getByRole("option", { name: "No workspaces" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Manage workspaces" })).toHaveAttribute(
      "href",
      "/workspaces",
    );
    expect(screen.getByText("No workspaces available")).toBeInTheDocument();
  });

  it("shows a workspace loading state while the context resolves", async () => {
    mocks.workspacesLoading = true;
    mocks.workspaces = [];
    mocks.workspace = null;
    renderAt("/audit");
    expect(await screen.findByRole("option", { name: "Loading workspaces…" })).toBeInTheDocument();
    expect(screen.getByLabelText("Workspace")).toBeDisabled();
    expect(screen.getAllByText("Loading audit events…").length).toBeGreaterThan(0);
  });
});
