import {
  createMemoryHistory,
  createRootRoute,
  createRoute,
  createRouter,
  Outlet,
  RouterProvider,
  useLocation,
  useNavigate,
} from "@tanstack/react-router";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ConfigEntryOut, ConfigListOut } from "../../api/types";
import { SettingsPage } from "./settings-page";

const mocks = vi.hoisted(() => ({
  config: {
    data: undefined as ConfigListOut | undefined,
    isLoading: false,
    isError: false,
    error: null,
    refetch: vi.fn(),
  },
  updateMutate: vi.fn(),
}));

vi.mock("../../api/hooks", () => ({
  useConfig: () => mocks.config,
  useUpdateConfig: () => ({ mutateAsync: mocks.updateMutate, isPending: false }),
  useClearConfigSecret: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useReloadConfig: () => ({ mutateAsync: vi.fn(), isPending: false }),
}));

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

function entry(overrides: Partial<ConfigEntryOut>): ConfigEntryOut {
  return {
    key: "key",
    value: "",
    effective_value: "",
    type: "string",
    section: "database",
    section_label: "Database",
    description: "",
    label: "Setting",
    order: 1,
    wizard_group: null,
    visible_when: null,
    ui_group: null,
    ui_group_label: null,
    ui_group_order: 0,
    advanced: false,
    default: null,
    secret: false,
    restart_required: false,
    ui_hidden: false,
    optional: false,
    pending_restart: false,
    minimum: null,
    maximum: null,
    exclusive_minimum: false,
    choices: null,
    revision: 1,
    updated_at: null,
    updated_by: null,
    configured: false,
    hint: null,
    ...overrides,
  };
}

function configData(): ConfigListOut {
  return {
    revision: 7,
    sections: ["general", "database"],
    section_labels: { general: "General", database: "Database" },
    wizard_groups: [],
    entries: [
      entry({
        key: "log_level",
        label: "Log level",
        value: "info",
        section: "general",
        section_label: "General",
      }),
      entry({
        key: "db_retry_max_attempts",
        label: "DB retry max attempts",
        value: 3,
        type: "int",
        minimum: 1,
        section: "database",
        section_label: "Database",
      }),
    ],
  };
}

function LocationProbe() {
  const location = useLocation();
  const navigate = useNavigate();
  return (
    <div>
      <span data-testid="location">{location.pathname}</span>
      <button type="button" onClick={() => void navigate({ to: "/agents" })}>
        go-agents
      </button>
      <button
        type="button"
        onClick={() => void navigate({ to: "/settings/$section", params: { section: "general" } })}
      >
        go-settings-general
      </button>
    </div>
  );
}

function renderAt(initialPath: string) {
  const rootRoute = createRootRoute({
    component: () => (
      <>
        <LocationProbe />
        <Outlet />
      </>
    ),
  });
  const settingsRoute = createRoute({
    getParentRoute: () => rootRoute,
    path: "/settings/$section",
    component: SettingsPage,
  });
  const agentsRoute = createRoute({
    getParentRoute: () => rootRoute,
    path: "/agents",
    component: () => <p>agents page</p>,
  });
  const router = createRouter({
    routeTree: rootRoute.addChildren([settingsRoute, agentsRoute]),
    history: createMemoryHistory({ initialEntries: [initialPath] }),
  });
  return render(<RouterProvider router={router} />);
}

function location(): string {
  return screen.getByTestId("location").textContent ?? "";
}

beforeEach(() => {
  mocks.config.data = configData();
  mocks.config.refetch.mockResolvedValue({ data: configData() });
  mocks.updateMutate.mockResolvedValue({
    revision: 8,
    applied: [],
    applied_now: [],
    restart_required: [],
  });
});

describe("SettingsPage unsaved-changes guard on the real router", () => {
  it("allows section switches but blocks leaving, and keep editing cancels the navigation", async () => {
    renderAt("/settings/database");
    fireEvent.change(await screen.findByLabelText("DB retry max attempts"), {
      target: { value: "5" },
    });

    fireEvent.click(screen.getByRole("button", { name: "go-settings-general" }));
    await waitFor(() => expect(location()).toBe("/settings/general"));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(await screen.findByLabelText("Log level")).toHaveValue("info");

    fireEvent.click(screen.getByRole("button", { name: "go-agents" }));
    const dialog = await screen.findByRole("dialog", { name: "Unsaved settings changes" });
    expect(location()).toBe("/settings/general");

    fireEvent.click(within(dialog).getByRole("button", { name: "Keep editing" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(location()).toBe("/settings/general");
  });

  it("proceeds to the target route after discarding", async () => {
    renderAt("/settings/database");
    fireEvent.change(await screen.findByLabelText("DB retry max attempts"), {
      target: { value: "5" },
    });

    fireEvent.click(screen.getByRole("button", { name: "go-agents" }));
    const dialog = await screen.findByRole("dialog", { name: "Unsaved settings changes" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Discard and leave" }));

    await waitFor(() => expect(location()).toBe("/agents"));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });
});
