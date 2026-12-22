import { expectNoSeriousAxeViolations } from "@jakeperalta7/ui-components/test/axe";
import {
  createMemoryHistory,
  createRootRoute,
  createRoute,
  createRouter,
  Outlet,
  RouterProvider,
  useLocation,
  useRouter,
} from "@tanstack/react-router";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "../../api/client";
import { promoteCatalogRevision } from "../../api/endpoints";
import type {
  CatalogPromoteOut,
  CatalogRevisionDetailOut,
  CatalogRevisionOut,
} from "../../api/types";
import { validateRevisionSearch } from "../../lib/route-search";
import { CatalogRevisionsPage } from "./catalog-revisions-page";

const HASH = "a".repeat(64);
const HASH2 = "b".repeat(64);

function revisionOut(overrides: Partial<CatalogRevisionOut>): CatalogRevisionOut {
  return {
    id: 1,
    content_hash: HASH,
    source: "startup-sync",
    state: "promoted",
    created_at: "2026-12-15T00:00:00Z",
    promoted_at: "2026-12-15T00:00:00Z",
    hitl_recheck_status: "complete",
    hitl_recheck_at: "2026-12-15T00:01:00Z",
    hitl_recheck_report: { status: "complete", mcps: [] },
    ...overrides,
  } as CatalogRevisionOut;
}

const stagedDetail = {
  ...revisionOut({
    id: 2,
    content_hash: HASH2,
    state: "staged",
    promoted_at: null,
    hitl_recheck_status: "pending",
    hitl_recheck_at: null,
    hitl_recheck_report: {
      version: 1,
      status: "pending",
      mcps: [
        {
          catalog_key: "everything",
          mcp_id: 5,
          mcp_name: "everything-mcp",
          status: "pending",
          pre_tools: { dangerous_tool: "destructive" },
          grants: [],
        },
      ],
    },
  }),
  snapshot: [
    {
      key: "everything",
      image: "example/test:v2",
      headers: { Authorization: "Bearer real-secret", "X-Api-Key": "planted-raw-key" },
      env: [{ name: "TOKEN", default: null, secret: true }],
    },
  ],
  current_promoted_revision_id: 1,
  diff: {
    added: [],
    removed: [],
    changed: [
      {
        key: "everything",
        fields: { image: { from: "example/test:v1", to: "example/test:v2" } },
        env_changes: { added: [], removed: [], changed: [] },
      },
    ],
  },
  preflight: {
    ok: true,
    errors: [],
    diff: { added: [], removed: [], changed: [] },
    hitl_impact: [
      {
        catalog_key: "everything",
        mcp_id: 5,
        mcp_name: "everything-mcp",
        change: "changed",
        grants: [{ policy_id: 3, tool_name: "dangerous_tool", tool_class: null }],
      },
    ],
  },
} as unknown as CatalogRevisionDetailOut;

const mocks = vi.hoisted(() => ({
  promoteMutate: vi.fn(),
  rollbackMutate: vi.fn(),
  toastSuccess: vi.fn(),
  toastError: vi.fn(),
  revisionsRefetch: vi.fn(),
  adminCatalogRefetch: vi.fn(),
  detailRefetch: vi.fn(),
  revisionsData: null as unknown,
  detailData: null as unknown,
}));

vi.mock("../../api/hooks", () => ({
  useCatalogRevisions: () => ({
    data: mocks.revisionsData,
    isLoading: false,
    isError: false,
    error: null,
    refetch: mocks.revisionsRefetch,
  }),
  useCatalogRevision: () => ({
    data: mocks.detailData,
    isLoading: false,
    isError: false,
    error: null,
    refetch: mocks.detailRefetch,
  }),
  useAdminCatalog: () => ({
    data: { revision: 7, entries: [] },
    isLoading: false,
    isError: false,
    error: null,
    refetch: mocks.adminCatalogRefetch,
  }),
  usePromoteCatalogRevision: () => ({ mutateAsync: mocks.promoteMutate, isPending: false }),
  useRollbackCatalogRevision: () => ({ mutateAsync: mocks.rollbackMutate, isPending: false }),
}));

vi.mock("sonner", () => ({
  toast: { success: mocks.toastSuccess, error: mocks.toastError },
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

// The page reads its selection from route search, so it must render inside a
// real router whose route ids match the app tree (/protected/admin/...).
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
  const adminRoute = createRoute({
    getParentRoute: () => protectedRoute,
    id: "admin",
    component: Outlet,
  });
  const revisionsRoute = createRoute({
    getParentRoute: () => adminRoute,
    path: "/mcps/revisions",
    validateSearch: validateRevisionSearch,
    component: CatalogRevisionsPage,
  });
  const router = createRouter({
    routeTree: rootRoute.addChildren([
      protectedRoute.addChildren([adminRoute.addChildren([revisionsRoute])]),
    ]),
    history: createMemoryHistory({ initialEntries: [initialPath] }),
  });
  return render(<RouterProvider router={router} />);
}

function setList(previous: number | null) {
  mocks.revisionsData = {
    revisions: [
      revisionOut({}),
      revisionOut({
        id: 2,
        content_hash: HASH2,
        state: "staged",
        promoted_at: null,
        hitl_recheck_status: "pending",
        hitl_recheck_at: null,
      }),
    ],
    promoted_revision_id: 1,
    previous_promoted_revision_id: previous,
  };
  mocks.detailData = stagedDetail;
}

beforeEach(() => {
  vi.clearAllMocks();
  setList(null);
  mocks.promoteMutate.mockResolvedValue({
    revision_id: 2,
    content_hash: HASH2,
    state: "promoted",
    promoted_revision_id: 2,
    previous_promoted_revision_id: 1,
    revision: 8,
    hitl_recheck_status: "complete",
    hitl_recheck_at: "2026-12-15T00:02:00Z",
    hitl_recheck_report: { status: "complete", summary: { flagged_mcp_count: 1 } },
  } as CatalogPromoteOut);
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const createObjectURL = vi.fn((_blob: Blob) => "blob:snapshot");
const revokeObjectURL = vi.fn();

beforeEach(() => {
  createObjectURL.mockClear();
  revokeObjectURL.mockClear();
  Object.defineProperty(URL, "createObjectURL", { value: createObjectURL, configurable: true });
  Object.defineProperty(URL, "revokeObjectURL", { value: revokeObjectURL, configurable: true });
});

describe("CatalogRevisionsPage", () => {
  it("renders revisions and disables promote for the already-promoted revision", async () => {
    renderAt("/mcps/revisions");
    expect(await screen.findByText("#1")).toBeInTheDocument();
    expect(screen.getByText("#2")).toBeInTheDocument();
    expect(screen.getByText("Current")).toBeInTheDocument();
    const promoteButton = screen.getByRole("button", { name: /Promote revision/ });
    expect(promoteButton).toBeDisabled();
    expect(screen.getByText("Already the promoted revision")).toBeInTheDocument();
  });

  it("promotes a staged revision with the loaded concurrency token", async () => {
    renderAt("/mcps/revisions");
    fireEvent.click(await screen.findByText("#2"));
    expect(await screen.findByText("Diff vs current promoted")).toBeInTheDocument();
    expect(screen.getByText(/dangerous_tool/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Promote revision/ }));
    const confirmButtons = await screen.findAllByRole("button", { name: "Promote revision" });
    fireEvent.click(confirmButtons[confirmButtons.length - 1]);

    await waitFor(() => expect(mocks.promoteMutate).toHaveBeenCalled());
    expect(mocks.promoteMutate).toHaveBeenCalledWith({
      id: 2,
      expectedRevision: 7,
      expectedPromotedRevisionId: 1,
    });
    await waitFor(() => expect(mocks.toastSuccess).toHaveBeenCalled());
  });

  it("disables rollback when there is no previous promoted revision", async () => {
    renderAt("/mcps/revisions");
    const rollback = await screen.findByRole("button", { name: /Roll back/ });
    expect(rollback).toBeDisabled();
    expect(rollback).toHaveAttribute("title", "No previous promoted revision to roll back to");
  });

  it("surfaces a 409 conflict as an error and refreshes loaded state", async () => {
    mocks.promoteMutate.mockRejectedValue(
      new ApiError({
        status: 409,
        message: "catalog changed concurrently (expected 7, current 8)",
      }),
    );
    renderAt("/mcps/revisions");
    fireEvent.click(await screen.findByText("#2"));
    const promoteButton = screen.getByRole("button", { name: /Promote revision/ });
    await waitFor(() => expect(promoteButton).toBeEnabled());
    fireEvent.click(promoteButton);
    const confirmButtons = await screen.findAllByRole("button", { name: "Promote revision" });
    fireEvent.click(confirmButtons[confirmButtons.length - 1]);

    await waitFor(() => expect(mocks.toastError).toHaveBeenCalled());
    expect(mocks.revisionsRefetch).toHaveBeenCalled();
  });

  it("writes no params on default mount (derived promoted default)", async () => {
    renderAt("/mcps/revisions");
    expect(await screen.findByText("#1")).toBeInTheDocument();
    expect(screen.getByTestId("location")).toHaveTextContent("/mcps/revisions");
  });

  it("deep-link ?revision=2 selects the staged revision", async () => {
    renderAt("/mcps/revisions");
    fireEvent.click(await screen.findByText("#2"));
    await waitFor(() => expect(screen.getByTestId("location")).toHaveTextContent("revision=2"));
    expect(await screen.findByText("Diff vs current promoted")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "probe-back" }));
    await waitFor(() =>
      expect(screen.getByTestId("location")).toHaveTextContent("/mcps/revisions"),
    );
    expect(screen.getByTestId("location")).not.toHaveTextContent("revision=");
    expect(screen.getByText("Already the promoted revision")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "probe-forward" }));
    await waitFor(() => expect(screen.getByTestId("location")).toHaveTextContent("revision=2"));
  });

  it("deep-link ?revision=2 selects the staged revision on load", async () => {
    renderAt("/mcps/revisions?revision=2");
    const promoteButton = await screen.findByRole("button", { name: /Promote revision/ });
    expect(promoteButton).toBeEnabled();
    expect(screen.getByTestId("location")).toHaveTextContent("revision=2");
  });

  it("downloads a masked snapshot and offers no full-values export", async () => {
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});

    renderAt("/mcps/revisions?revision=2");
    const downloadButton = await screen.findByRole("button", { name: /Download snapshot/ });
    const describedBy = downloadButton.getAttribute("aria-describedby");
    expect(describedBy).toBe("catalog-snapshot-masking-caption");
    expect(document.getElementById(describedBy as string)).toHaveTextContent(
      "JSON with header values masked.",
    );
    fireEvent.click(downloadButton);

    expect(createObjectURL).toHaveBeenCalledWith(expect.any(Blob));
    const blob = createObjectURL.mock.calls[0][0] as Blob;
    const text = await blob.text();
    expect(text).toContain('"Authorization": "***"');
    expect(text).toContain('"X-Api-Key": "***"');
    expect(text).not.toContain("real-secret");
    expect(text).not.toContain("planted-raw-key");

    expect(click).toHaveBeenCalled();
    const anchor = click.mock.instances[0] as unknown as HTMLAnchorElement;
    expect(anchor.download).toBe("mcp-catalog-revision-2-bbbbbbbbbbbb.json");
    await waitFor(() => expect(revokeObjectURL).toHaveBeenCalledWith("blob:snapshot"));

    expect(screen.queryByRole("button", { name: /full values/i })).not.toBeInTheDocument();
    expect(screen.queryByText(/unmasked|full values/i)).not.toBeInTheDocument();
  });

  it("downloads an empty snapshot as a valid payload with entry_count 0", async () => {
    mocks.detailData = { ...stagedDetail, snapshot: [] } as unknown as CatalogRevisionDetailOut;
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});

    renderAt("/mcps/revisions?revision=2");
    fireEvent.click(await screen.findByRole("button", { name: /Download snapshot/ }));

    expect(createObjectURL).toHaveBeenCalledWith(expect.any(Blob));
    const blob = createObjectURL.mock.calls[0][0] as Blob;
    const payload = JSON.parse(await blob.text()) as {
      entry_count: number;
      entries: unknown[];
      headers_masked: boolean;
      revision_id: number;
    };
    expect(payload.entry_count).toBe(0);
    expect(payload.entries).toEqual([]);
    expect(payload.headers_masked).toBe(true);
    expect(payload.revision_id).toBe(2);

    const anchor = click.mock.instances[0] as unknown as HTMLAnchorElement;
    expect(anchor.download).toBe("mcp-catalog-revision-2-bbbbbbbbbbbb.json");
    await waitFor(() => expect(revokeObjectURL).toHaveBeenCalledWith("blob:snapshot"));
  });

  it("has no serious axe violations on the revision detail", async () => {
    renderAt("/mcps/revisions?revision=2");
    expect(await screen.findByText("Diff vs current promoted")).toBeInTheDocument();
    await expectNoSeriousAxeViolations(document.body);
  });

  it("unknown ?revision=999 falls back to the promoted revision", async () => {
    renderAt("/mcps/revisions?revision=999");
    const promoteButton = await screen.findByRole("button", { name: /Promote revision/ });
    expect(promoteButton).toBeDisabled();
    expect(screen.getByText("Already the promoted revision")).toBeInTheDocument();
  });
});

describe("promoteCatalogRevision client", () => {
  it("posts expected_revision and expected_promoted_revision_id as query params", async () => {
    const fetchMock = vi.fn(
      async () =>
        ({
          status: 200,
          ok: true,
          text: async () => JSON.stringify({ revision_id: 2 }),
        }) as unknown as Response,
    );
    vi.stubGlobal("fetch", fetchMock);
    await promoteCatalogRevision(2, 7, 1);
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toContain("/api/admin/mcp-catalog/revisions/2/promote?");
    expect(url).toContain("expected_revision=7");
    expect(url).toContain("expected_promoted_revision_id=1");
    expect(init.method).toBe("POST");
  });
});
