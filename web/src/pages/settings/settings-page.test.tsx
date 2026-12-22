import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ConfigEntryOut, ConfigListOut } from "../../api/types";
import { SettingsPage } from "./settings-page";

const mocks = vi.hoisted(() => ({
  section: "database",
  config: {
    data: undefined as ConfigListOut | undefined,
    isLoading: false,
    isError: false,
    error: null,
    refetch: vi.fn(),
  },
  updateMutate: vi.fn(),
  clearSecretMutate: vi.fn(),
  reloadMutate: vi.fn(),
  toastSuccess: vi.fn(),
  toastError: vi.fn(),
  blocker: {
    status: "idle" as "idle" | "blocked",
    proceed: vi.fn(),
    reset: vi.fn(),
  },
  blockerOptions: null as null | {
    shouldBlockFn: (args: {
      current: { pathname: string };
      next: { pathname: string };
      action: string;
    }) => boolean;
    enableBeforeUnload?: boolean | (() => boolean);
  },
}));

vi.mock("../../api/hooks", () => ({
  useConfig: () => mocks.config,
  useUpdateConfig: () => ({ mutateAsync: mocks.updateMutate, isPending: false }),
  useClearConfigSecret: () => ({ mutateAsync: mocks.clearSecretMutate, isPending: false }),
  useReloadConfig: () => ({ mutateAsync: mocks.reloadMutate, isPending: false }),
}));

vi.mock("@tanstack/react-router", () => ({
  Navigate: ({ to }: { to: string }) => <span data-testid="navigate">{to}</span>,
  useParams: () => ({ section: mocks.section }),
  useBlocker: (options: NonNullable<typeof mocks.blockerOptions>) => {
    mocks.blockerOptions = options;
    return mocks.blocker;
  },
}));

vi.mock("sonner", () => ({
  toast: { success: mocks.toastSuccess, error: mocks.toastError },
}));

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

const DB_RETRY_ENTRIES = [
  entry({
    key: "db_retry_max_attempts",
    label: "DB retry max attempts",
    value: 3,
    type: "int",
    minimum: 1,
    section: "database",
    section_label: "Database",
    order: 1,
  }),
  entry({
    key: "db_retry_base_delay_ms",
    label: "DB retry base delay (ms)",
    value: 100,
    type: "int",
    minimum: 1,
    section: "database",
    section_label: "Database",
    order: 2,
  }),
  entry({
    key: "db_retry_max_delay_ms",
    label: "DB retry max delay (ms)",
    value: 5000,
    type: "int",
    minimum: 1,
    section: "database",
    section_label: "Database",
    order: 3,
  }),
];

const RBAC_ENTRY = entry({
  key: "rbac_cache_ttl",
  label: "RBAC cache TTL",
  value: 30,
  type: "int",
  minimum: 1,
  section: "tools-discovery",
  section_label: "Tools & discovery",
});

function configData(overrides: Partial<ConfigListOut> = {}): ConfigListOut {
  return {
    revision: 7,
    sections: ["tools-discovery", "database"],
    section_labels: { "tools-discovery": "Tools & discovery", database: "Database" },
    wizard_groups: [],
    entries: [...DB_RETRY_ENTRIES, RBAC_ENTRY],
    ...overrides,
  };
}

function shouldBlock(nextPath: string, currentPath = "/settings/database"): boolean {
  if (!mocks.blockerOptions) throw new Error("useBlocker was not called");
  return mocks.blockerOptions.shouldBlockFn({
    current: { pathname: currentPath },
    next: { pathname: nextPath },
    action: "PUSH",
  });
}

function beforeUnloadEnabled(): boolean {
  const option = mocks.blockerOptions?.enableBeforeUnload;
  return typeof option === "function" ? option() : Boolean(option);
}

beforeEach(() => {
  mocks.blocker.status = "idle";
  mocks.blocker.proceed.mockReset();
  mocks.blocker.reset.mockReset();
  mocks.blockerOptions = null;
  mocks.section = "database";
  mocks.config.data = configData();
  mocks.config.isError = false;
  mocks.config.isLoading = false;
  mocks.config.refetch.mockResolvedValue({ data: configData({ revision: 8 }) });
  mocks.updateMutate.mockResolvedValue({
    revision: 8,
    applied: [],
    applied_now: [],
    restart_required: [],
  });
  mocks.clearSecretMutate.mockResolvedValue({ revision: 8 });
  mocks.reloadMutate.mockResolvedValue({ revision: 8 });
});

describe("SettingsPage runtime tuning fields", () => {
  it("renders the Database section keys and saves an edited retry bound", async () => {
    render(<SettingsPage />);

    expect(await screen.findByRole("heading", { name: "Database" })).toBeInTheDocument();
    const maxAttempts = screen.getByLabelText("DB retry max attempts");
    expect(maxAttempts).toHaveValue(3);
    expect(screen.getByLabelText("DB retry base delay (ms)")).toHaveValue(100);
    expect(screen.getByLabelText("DB retry max delay (ms)")).toHaveValue(5000);

    fireEvent.change(maxAttempts, { target: { value: "5" } });
    fireEvent.click(screen.getByRole("button", { name: "Save section" }));

    await waitFor(() =>
      expect(mocks.updateMutate).toHaveBeenCalledWith({
        changes: { db_retry_max_attempts: 5 },
        expected_revision: 7,
      }),
    );
  });

  it("renders rbac_cache_ttl in Tools & discovery and saves it", async () => {
    mocks.section = "tools-discovery";
    render(<SettingsPage />);

    expect(await screen.findByRole("heading", { name: "Tools & discovery" })).toBeInTheDocument();
    const ttl = screen.getByLabelText("RBAC cache TTL");
    expect(ttl).toHaveValue(30);

    fireEvent.change(ttl, { target: { value: "45" } });
    fireEvent.click(screen.getByRole("button", { name: "Save section" }));

    await waitFor(() =>
      expect(mocks.updateMutate).toHaveBeenCalledWith({
        changes: { rbac_cache_ttl: 45 },
        expected_revision: 7,
      }),
    );
  });

  it("rejects an out-of-range retry value before calling the API", async () => {
    render(<SettingsPage />);

    const maxAttempts = await screen.findByLabelText("DB retry max attempts");
    fireEvent.change(maxAttempts, { target: { value: "0" } });
    fireEvent.click(screen.getByRole("button", { name: "Save section" }));

    expect(await screen.findByText("Must be at least 1.")).toBeInTheDocument();
    expect(mocks.updateMutate).not.toHaveBeenCalled();
  });

  it("shows an accessible post-save restart notice for restart-required keys", async () => {
    mocks.section = "general";
    mocks.config.data = configData({
      sections: ["general"],
      section_labels: { general: "General" },
      entries: [
        entry({
          key: "log_level",
          label: "Log level",
          value: "info",
          section: "general",
          section_label: "General",
          restart_required: true,
        }),
      ],
    });
    mocks.updateMutate.mockResolvedValue({
      revision: 8,
      applied: ["log_level"],
      applied_now: [],
      restart_required: ["log_level"],
    });
    render(<SettingsPage />);

    const input = await screen.findByLabelText(/Log level/);
    fireEvent.change(input, { target: { value: "warning" } });
    fireEvent.click(screen.getByRole("button", { name: "Save section" }));

    const notice = await screen.findByRole("status");
    expect(notice).toHaveTextContent("Restart mcp-gateway to apply: Log level.");
  });
});

describe("SettingsPage unsaved-changes guard", () => {
  it("blocks leaving settings, allows section switches, and guards unload only while dirty", async () => {
    render(<SettingsPage />);
    await screen.findByLabelText("DB retry max attempts");
    expect(shouldBlock("/agents")).toBe(false);
    expect(beforeUnloadEnabled()).toBe(false);

    fireEvent.change(screen.getByLabelText("DB retry max attempts"), { target: { value: "5" } });

    await waitFor(() => expect(shouldBlock("/agents")).toBe(true));
    expect(shouldBlock("/settings/general")).toBe(false);
    expect(shouldBlock("/settings/trusted-cas")).toBe(true);
    expect(beforeUnloadEnabled()).toBe(true);
  });

  it("keeps the draft (and the guard) when switching settings sections", async () => {
    const { rerender } = render(<SettingsPage />);
    fireEvent.change(await screen.findByLabelText("DB retry max attempts"), {
      target: { value: "5" },
    });
    mocks.section = "tools-discovery";
    rerender(<SettingsPage />);
    expect(await screen.findByLabelText("RBAC cache TTL")).toBeInTheDocument();
    await waitFor(() => expect(shouldBlock("/agents")).toBe(true));
    expect(screen.queryByLabelText("DB retry max attempts")).not.toBeInTheDocument();
  });

  it("clears the guard after a successful save", async () => {
    render(<SettingsPage />);
    fireEvent.change(await screen.findByLabelText("DB retry max attempts"), {
      target: { value: "5" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save section" }));
    await waitFor(() => expect(mocks.updateMutate).toHaveBeenCalled());
    await waitFor(() => expect(shouldBlock("/agents")).toBe(false));
    expect(beforeUnloadEnabled()).toBe(false);
  });

  it("clears the guard after discarding", async () => {
    render(<SettingsPage />);
    fireEvent.change(await screen.findByLabelText("DB retry max attempts"), {
      target: { value: "5" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Discard changes" }));
    await waitFor(() => expect(shouldBlock("/agents")).toBe(false));
  });

  it("does not flag a value edited back to the saved value", async () => {
    render(<SettingsPage />);
    const input = await screen.findByLabelText("DB retry max attempts");
    fireEvent.change(input, { target: { value: "5" } });
    fireEvent.change(input, { target: { value: "3" } });
    await waitFor(() => expect(shouldBlock("/agents")).toBe(false));
    expect(screen.getByRole("button", { name: "Save section" })).toBeDisabled();
  });

  it("offers keep editing, save and leave, and discard in the blocker dialog", async () => {
    mocks.blocker.status = "blocked";
    render(<SettingsPage />);
    fireEvent.change(await screen.findByLabelText("DB retry max attempts"), {
      target: { value: "5" },
    });

    fireEvent.click(await screen.findByRole("button", { name: "Keep editing" }));
    expect(mocks.blocker.reset).toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "Save section and leave" }));
    await waitFor(() => expect(mocks.updateMutate).toHaveBeenCalled());
    await waitFor(() => expect(mocks.blocker.proceed).toHaveBeenCalled());
  });

  it("only offers discard when unsaved edits span sections", async () => {
    mocks.blocker.status = "blocked";
    const { rerender } = render(<SettingsPage />);
    fireEvent.change(await screen.findByLabelText("DB retry max attempts"), {
      target: { value: "5" },
    });
    mocks.section = "tools-discovery";
    rerender(<SettingsPage />);
    fireEvent.change(await screen.findByLabelText("RBAC cache TTL"), { target: { value: "45" } });

    expect(
      screen.queryByRole("button", { name: "Save section and leave" }),
    ).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Discard and leave" }));
    expect(mocks.blocker.proceed).toHaveBeenCalled();
  });
});
