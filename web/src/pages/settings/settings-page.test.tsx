import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expectNoSeriousAxeViolations } from "@ui/test/axe";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ConfigEntryOut, ConfigListOut } from "../../api/types";
import { SettingsDraftProvider, useSettingsDraft } from "../../contexts/settings-draft-context";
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
  updateReset: vi.fn(),
  reloadMutate: vi.fn(),
  toastSuccess: vi.fn(),
  toastError: vi.fn(),
  blocker: {
    status: "idle" as "idle" | "blocked",
    proceed: vi.fn(),
    reset: vi.fn(),
  },
  navigate: vi.fn(),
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
  useUpdateConfig: () => ({
    mutateAsync: mocks.updateMutate,
    reset: mocks.updateReset,
    isPending: false,
  }),
  useReloadConfig: () => ({ mutateAsync: mocks.reloadMutate, isPending: false }),
}));

vi.mock("@tanstack/react-router", () => ({
  Navigate: ({ to, hash }: { to: string; hash?: string }) => (
    <span data-testid="navigate">{hash ? `${to}#${hash.replace(/^#/, "")}` : to}</span>
  ),
  useParams: () => ({ section: mocks.section }),
  useNavigate: () => mocks.navigate,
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

function DirtyProbe() {
  const { dirtySections } = useSettingsDraft();
  return <span data-testid="dirty-sections">{[...dirtySections].sort().join(",")}</span>;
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
  mocks.navigate.mockReset();
  window.location.hash = "";
  mocks.blocker.status = "idle";
  mocks.blocker.proceed.mockReset();
  mocks.blocker.reset.mockReset();
  mocks.blockerOptions = null;
  mocks.section = "database";
  mocks.config.data = configData();
  mocks.config.isError = false;
  mocks.config.isLoading = false;
  mocks.config.refetch.mockImplementation(async () => {
    // A real refetch returns fresh server data with a new revision.
    mocks.config.data = mocks.config.data
      ? { ...mocks.config.data, revision: (mocks.config.data.revision ?? 0) + 1 }
      : undefined;
    return { data: mocks.config.data };
  });
  mocks.updateReset.mockReset();
  mocks.updateMutate.mockResolvedValue({
    revision: 8,
    applied: [],
    applied_now: [],
    restart_required: [],
  });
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
        secrets: {},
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
        secrets: {},
        expected_revision: 7,
      }),
    );
  });

  it("does not flag a string_list edited back to its baseline text", async () => {
    mocks.config.data = configData({
      entries: [
        entry({
          key: "allowed_origins",
          label: "Allowed origins",
          type: "string_list",
          value: ["a.example", "b.example"],
          section: "database",
          section_label: "Database",
        }),
      ],
    });
    render(<SettingsPage />);

    const input = await screen.findByLabelText("Allowed origins");
    expect(input).toHaveValue("a.example, b.example");
    fireEvent.change(input, { target: { value: "a.example,b.example" } });

    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Save section" })).toBeDisabled(),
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

    // The draft survives switching back, not just the dirty flag.
    mocks.section = "database";
    rerender(<SettingsPage />);
    expect(await screen.findByLabelText("DB retry max attempts")).toHaveValue(5);
  });

  it("keeps another section's draft and marker when one section is saved", async () => {
    const view = (section: string) => {
      mocks.section = section;
      return (
        <SettingsDraftProvider>
          <SettingsPage />
          <DirtyProbe />
        </SettingsDraftProvider>
      );
    };
    const { rerender } = render(view("database"));
    fireEvent.change(await screen.findByLabelText("DB retry max attempts"), {
      target: { value: "5" },
    });
    rerender(view("tools-discovery"));
    fireEvent.change(await screen.findByLabelText("RBAC cache TTL"), { target: { value: "45" } });
    expect(screen.getByTestId("dirty-sections").textContent).toBe("database,tools-discovery");

    fireEvent.click(screen.getByRole("button", { name: "Save section" }));
    await waitFor(() =>
      expect(mocks.updateMutate).toHaveBeenCalledWith({
        changes: { rbac_cache_ttl: 45 },
        secrets: {},
        expected_revision: 7,
      }),
    );
    await waitFor(() => expect(mocks.config.refetch).toHaveBeenCalled());
    await waitFor(() => expect(screen.getByTestId("dirty-sections").textContent).toBe("database"));
    expect(screen.getByRole("button", { name: "Save section" })).toBeDisabled();

    rerender(view("database"));
    expect(await screen.findByLabelText("DB retry max attempts")).toHaveValue(5);
    expect(shouldBlock("/agents")).toBe(true);
  });

  it("does not leave when save-and-leave validation fails", async () => {
    mocks.blocker.status = "blocked";
    render(<SettingsPage />);
    fireEvent.change(await screen.findByLabelText("DB retry max attempts"), {
      target: { value: "0" },
    });

    fireEvent.click(screen.getByRole("button", { name: "Save section and leave" }));

    const dialog = await screen.findByRole("dialog");
    expect(
      await within(dialog).findByText("Fix the highlighted fields before saving."),
    ).toBeInTheDocument();
    expect(mocks.updateMutate).not.toHaveBeenCalled();
    expect(mocks.blocker.proceed).not.toHaveBeenCalled();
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
    fireEvent.click(screen.getByRole("button", { name: "Discard section" }));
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
    fireEvent.click(screen.getByRole("button", { name: "Discard all and leave" }));
    expect(mocks.blocker.proceed).toHaveBeenCalled();
  });
});

interface GroupedOptions {
  authMode?: string;
  tuningValue?: number;
  tuningPendingRestart?: boolean;
  secretConfigured?: boolean;
}

function groupedConfig({
  authMode = "api_key",
  tuningValue = 3600,
  tuningPendingRestart = false,
  secretConfigured = false,
}: GroupedOptions = {}): ConfigListOut {
  return {
    revision: authMode === "oauth2" ? 8 : 7,
    sections: ["authentication", "sso-oidc"],
    section_labels: { authentication: "Authentication", "sso-oidc": "SSO / OIDC" },
    wizard_groups: [],
    entries: [
      entry({
        key: "agent_auth_mode",
        label: "Agent auth mode",
        value: authMode,
        type: "enum",
        choices: ["api_key", "oauth2"],
        section: "authentication",
        section_label: "Authentication",
        order: 1,
      }),
      entry({
        key: "oidc_issuer_url",
        label: "OIDC issuer URL",
        value: "",
        section: "sso-oidc",
        section_label: "SSO / OIDC",
        ui_group: "provider",
        ui_group_label: "Provider connection",
        ui_group_order: 0,
        visible_when: { key: "agent_auth_mode", equals: "oauth2" },
        default: "",
        order: 2,
      }),
      entry({
        key: "oidc_jwks_cache_ttl",
        label: "OIDC JWKS cache TTL",
        value: tuningValue,
        type: "int",
        minimum: 1,
        section: "sso-oidc",
        section_label: "SSO / OIDC",
        ui_group: "tuning",
        ui_group_label: "Tuning",
        ui_group_order: 1,
        advanced: true,
        default: 3600,
        pending_restart: tuningPendingRestart,
        restart_required: true,
        order: 3,
      }),
      entry({
        key: "oidc_client_secret",
        label: "OIDC client secret",
        secret: true,
        configured: secretConfigured,
        section: "sso-oidc",
        section_label: "SSO / OIDC",
        ui_group: "secrets",
        ui_group_label: "Secrets",
        ui_group_order: 2,
        order: 4,
      }),
    ],
  };
}

describe("SettingsPage grouped sections", () => {
  function renderGrouped(options: GroupedOptions = {}) {
    mocks.section = "sso-oidc";
    mocks.config.data = groupedConfig(options);
    return render(<SettingsPage />);
  }

  it("renders groups in registry order with basic groups open and Advanced collapsed", async () => {
    renderGrouped({ authMode: "oauth2" });

    const provider = await screen.findByRole("button", { name: "Provider connection" });
    expect(provider).toHaveAttribute("aria-expanded", "true");
    const tuning = screen.getByRole("button", { name: "Advanced: Tuning" });
    expect(tuning).toHaveAttribute("aria-expanded", "false");
    expect(document.getElementById(tuning.getAttribute("aria-controls") ?? "")).toHaveAttribute(
      "hidden",
    );

    const headings = screen
      .getAllByRole("heading", { level: 3 })
      .map((heading) => heading.textContent);
    expect(headings).toEqual(["Provider connection", "Advanced: Tuning", "Secrets"]);
  });

  it("collapses an inactive conditional group with a note and auto-opens it when active", async () => {
    const { rerender } = renderGrouped({ authMode: "api_key" });

    expect(await screen.findByRole("button", { name: "Provider connection" })).toHaveAttribute(
      "aria-expanded",
      "false",
    );
    expect(screen.getByText(/Used when Agent auth mode is oauth2/)).toBeInTheDocument();

    mocks.config.data = groupedConfig({ authMode: "oauth2" });
    rerender(<SettingsPage />);
    expect(screen.getByRole("button", { name: "Provider connection" })).toHaveAttribute(
      "aria-expanded",
      "true",
    );
  });

  it("auto-expands Advanced on unsaved edits and shows group counts", async () => {
    renderGrouped();
    const tuning = screen.getByRole("button", { name: "Advanced: Tuning" });
    expect(tuning).toHaveAttribute("aria-expanded", "false");

    fireEvent.change(screen.getByLabelText("OIDC JWKS cache TTL"), { target: { value: "120" } });

    expect(tuning).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByText("1 unsaved")).toBeInTheDocument();
    expect(screen.getByText("1 customised")).toBeInTheDocument();
  });

  it("auto-expands Advanced when a field is invalid and focuses the first error", async () => {
    renderGrouped();
    const input = screen.getByLabelText("OIDC JWKS cache TTL");
    fireEvent.change(input, { target: { value: "0" } });
    fireEvent.click(screen.getByRole("button", { name: "Save section" }));

    const summary = (await screen.findByText("There is a problem")).closest(
      "[role='alert']",
    ) as HTMLElement;
    expect(within(summary).getByRole("link", { name: /OIDC JWKS cache TTL/ })).toHaveAttribute(
      "href",
      "#config-oidc_jwks_cache_ttl",
    );
    expect(input).toHaveFocus();
    expect(screen.getByText("1 error")).toBeInTheDocument();
  });

  it("auto-expands Advanced while a restart is pending", async () => {
    renderGrouped({ tuningPendingRestart: true });
    expect(screen.getByRole("button", { name: "Advanced: Tuning" })).toHaveAttribute(
      "aria-expanded",
      "true",
    );
    expect(screen.getByText("1 restart pending")).toBeInTheDocument();
  });

  it("expands and scrolls to a group targeted by the URL hash", async () => {
    const scrollSpy = vi.fn();
    const original = Element.prototype.scrollIntoView;
    Element.prototype.scrollIntoView = scrollSpy;
    window.location.hash = "#tuning";
    try {
      renderGrouped();
      expect(screen.getByRole("button", { name: "Advanced: Tuning" })).toHaveAttribute(
        "aria-expanded",
        "true",
      );
      await waitFor(() =>
        expect(scrollSpy).toHaveBeenCalledWith({ block: "start", behavior: "smooth" }),
      );
    } finally {
      Element.prototype.scrollIntoView = original;
    }
  });

  it("keeps a hash deep link when config data resolves asynchronously", async () => {
    const scrollSpy = vi.fn();
    const original = Element.prototype.scrollIntoView;
    Element.prototype.scrollIntoView = scrollSpy;
    window.location.hash = "#tuning";
    // jsdom queues a hashchange for the assignment above; let it settle before
    // mount so it cannot re-seed the target and mask the bug.
    await new Promise((resolve) => setTimeout(resolve, 0));
    mocks.section = "sso-oidc";
    // Hard load: Settings mounts before /api/admin/config resolves, so the
    // section is unknown on the first render.
    mocks.config.data = undefined;
    try {
      const { rerender } = render(<SettingsPage />);
      mocks.config.data = groupedConfig();
      rerender(<SettingsPage />);

      const tuning = await screen.findByRole("button", { name: "Advanced: Tuning" });
      expect(tuning).toHaveAttribute("aria-expanded", "true");
      expect(scrollSpy).toHaveBeenCalledWith({ block: "start", behavior: "smooth" });
    } finally {
      Element.prototype.scrollIntoView = original;
    }
  });

  it("keeps a group hash when normalizing a legacy alias URL", async () => {
    mocks.section = "oidc";
    mocks.config.data = groupedConfig();
    window.location.hash = "#tuning";
    render(<SettingsPage />);
    expect(await screen.findByTestId("navigate")).toHaveTextContent("/settings/$section#tuning");
  });

  it("lets the user collapse and re-expand a force-opened group", async () => {
    renderGrouped({ authMode: "oauth2" });
    const provider = await screen.findByRole("button", { name: "Provider connection" });
    expect(provider).toHaveAttribute("aria-expanded", "true");

    fireEvent.click(provider);
    expect(provider).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(provider);
    expect(provider).toHaveAttribute("aria-expanded", "true");
  });

  it("re-opens a manually collapsed group from its error summary link", async () => {
    renderGrouped();
    const input = screen.getByLabelText("OIDC JWKS cache TTL");
    fireEvent.change(input, { target: { value: "0" } });
    fireEvent.click(screen.getByRole("button", { name: "Save section" }));

    const summary = (await screen.findByText("There is a problem")).closest(
      "[role='alert']",
    ) as HTMLElement;
    const tuning = screen.getByRole("button", { name: "Advanced: Tuning" });
    expect(tuning).toHaveAttribute("aria-expanded", "true");

    fireEvent.click(tuning);
    expect(tuning).toHaveAttribute("aria-expanded", "false");

    fireEvent.click(within(summary).getByRole("link", { name: /OIDC JWKS cache TTL/ }));
    expect(tuning).toHaveAttribute("aria-expanded", "true");
    await waitFor(() => expect(input).toHaveFocus());
  });

  it("keeps a manual collapse of an Advanced group after an edit", async () => {
    renderGrouped();
    const tuning = screen.getByRole("button", { name: "Advanced: Tuning" });
    fireEvent.change(screen.getByLabelText("OIDC JWKS cache TTL"), { target: { value: "120" } });
    expect(tuning).toHaveAttribute("aria-expanded", "true");

    fireEvent.click(tuning);
    expect(tuning).toHaveAttribute("aria-expanded", "false");
  });

  it("lets the user collapse a hash-targeted group", async () => {
    window.location.hash = "#tuning";
    renderGrouped();
    const tuning = screen.getByRole("button", { name: "Advanced: Tuning" });
    expect(tuning).toHaveAttribute("aria-expanded", "true");

    fireEvent.click(tuning);
    expect(tuning).toHaveAttribute("aria-expanded", "false");
  });

  it("toggles the disclosure with the keyboard and keeps focus on the toggle", async () => {
    const user = userEvent.setup();
    renderGrouped();
    const tuning = screen.getByRole("button", { name: "Advanced: Tuning" });
    tuning.focus();
    expect(tuning).toHaveAttribute("aria-expanded", "false");

    await user.keyboard("{Enter}");
    expect(tuning).toHaveAttribute("aria-expanded", "true");
    await user.keyboard(" ");
    expect(tuning).toHaveAttribute("aria-expanded", "false");
    expect(tuning).toHaveFocus();
  });

  it("keeps the secrets card open while unset and collapses it once configured", async () => {
    const { unmount } = renderGrouped();
    const secrets = screen.getByRole("button", { name: "Secrets" });
    expect(secrets).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByText("0 of 1 secret configured")).toBeInTheDocument();
    unmount();

    renderGrouped({ secretConfigured: true });
    const configured = screen.getByRole("button", { name: "Secrets" });
    expect(configured).toHaveAttribute("aria-expanded", "false");
    expect(screen.getByText("1 of 1 secret configured")).toBeInTheDocument();
    fireEvent.click(configured);
    expect(configured).toHaveAttribute("aria-expanded", "true");
  });

  it("keeps a secret replacement in the draft and saves it with the section", async () => {
    renderGrouped({ secretConfigured: true });
    fireEvent.click(screen.getByRole("button", { name: "Secrets" }));

    fireEvent.click(screen.getByRole("button", { name: "Rotate secret OIDC client secret" }));
    const rotate = await screen.findByRole("dialog", { name: "Set OIDC client secret" });
    expect(rotate).toHaveTextContent("saved with the form");
    expect(rotate).not.toHaveTextContent("applies immediately");
    fireEvent.change(within(rotate).getByLabelText("New value"), {
      target: { value: "new-secret" },
    });
    fireEvent.change(within(rotate).getByLabelText("Confirm value"), {
      target: { value: "new-secret" },
    });
    fireEvent.click(within(rotate).getByRole("button", { name: "Use in draft" }));

    expect(
      await screen.findByText("Replacement pending: saved with this section."),
    ).toBeInTheDocument();
    expect(mocks.updateMutate).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "Save section" }));
    await waitFor(() =>
      expect(mocks.updateMutate).toHaveBeenCalledWith({
        changes: {},
        secrets: { oidc_client_secret: "new-secret" },
        expected_revision: 7,
      }),
    );
  });

  it("clears a secret only on save and resets the pending clear on discard", async () => {
    renderGrouped({ secretConfigured: true });
    fireEvent.click(screen.getByRole("button", { name: "Secrets" }));

    fireEvent.click(screen.getByRole("button", { name: "Clear secret OIDC client secret" }));
    const confirm = await screen.findByRole("dialog", { name: "Clear OIDC client secret?" });
    expect(confirm).toHaveTextContent("when this section is saved");
    fireEvent.click(within(confirm).getByRole("button", { name: "Clear on save" }));

    expect(
      await screen.findByText("Will be cleared when this section is saved."),
    ).toBeInTheDocument();
    expect(mocks.updateMutate).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "Discard section" }));
    await waitFor(() =>
      expect(
        screen.queryByText("Will be cleared when this section is saved."),
      ).not.toBeInTheDocument(),
    );
    expect(screen.getByText("Configured")).toBeInTheDocument();
  });

  it("saves a cleared secret as null and drops the mutation variables", async () => {
    renderGrouped({ secretConfigured: true });
    fireEvent.click(screen.getByRole("button", { name: "Secrets" }));

    fireEvent.click(screen.getByRole("button", { name: "Clear secret OIDC client secret" }));
    const confirm = await screen.findByRole("dialog", { name: "Clear OIDC client secret?" });
    fireEvent.click(within(confirm).getByRole("button", { name: "Clear on save" }));

    await screen.findByText("Will be cleared when this section is saved.");
    expect(mocks.updateMutate).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "Save section" }));
    await waitFor(() =>
      expect(mocks.updateMutate).toHaveBeenCalledWith({
        changes: {},
        secrets: { oidc_client_secret: null },
        expected_revision: 7,
      }),
    );
    await waitFor(() => expect(mocks.updateReset).toHaveBeenCalled());
  });

  it("keeps a draft secret change inside the leave guard", async () => {
    renderGrouped({ secretConfigured: true });
    fireEvent.click(screen.getByRole("button", { name: "Secrets" }));
    fireEvent.click(screen.getByRole("button", { name: "Clear secret OIDC client secret" }));
    fireEvent.click(
      within(await screen.findByRole("dialog")).getByRole("button", { name: "Clear on save" }),
    );

    await waitFor(() => expect(shouldBlock("/agents")).toBe(true));
    fireEvent.click(screen.getByRole("button", { name: "Discard section" }));
    await waitFor(() => expect(shouldBlock("/agents")).toBe(false));
  });

  it("scopes Discard to the active section and moves Discard all behind a confirmation", async () => {
    const view = (section: string) => {
      mocks.section = section;
      return (
        <SettingsDraftProvider>
          <SettingsPage />
          <DirtyProbe />
        </SettingsDraftProvider>
      );
    };
    const { rerender } = render(view("database"));
    fireEvent.change(await screen.findByLabelText("DB retry max attempts"), {
      target: { value: "5" },
    });
    rerender(view("tools-discovery"));
    fireEvent.change(await screen.findByLabelText("RBAC cache TTL"), { target: { value: "45" } });
    expect(screen.getByTestId("dirty-sections").textContent).toBe("database,tools-discovery");

    rerender(view("database"));
    fireEvent.click(screen.getByRole("button", { name: "Discard section" }));
    await waitFor(() =>
      expect(screen.getByTestId("dirty-sections").textContent).toBe("tools-discovery"),
    );

    fireEvent.click(screen.getByRole("button", { name: /Discard all changes/ }));
    const confirm = await screen.findByRole("dialog", { name: "Discard all unsaved changes?" });
    fireEvent.click(within(confirm).getByRole("button", { name: "Discard all" }));
    await waitFor(() => expect(screen.getByTestId("dirty-sections").textContent).toBe(""));
  });

  it("navigates from the mobile section selector and reflects the route", async () => {
    const { unmount } = render(<SettingsPage />);
    const select = await screen.findByLabelText("Section");
    expect(select).toHaveValue("database");

    fireEvent.change(select, { target: { value: "tools-discovery" } });
    expect(mocks.navigate).toHaveBeenCalledWith({
      to: "/settings/$section",
      params: { section: "tools-discovery" },
    });
    unmount();

    mocks.section = "tools-discovery";
    render(<SettingsPage />);
    expect(await screen.findByLabelText("Section")).toHaveValue("tools-discovery");
  });

  it("warns about cross-field combinations the backend rejects or that disable a feature", async () => {
    mocks.section = "general";
    mocks.config.data = configData({
      sections: ["general"],
      section_labels: { general: "General" },
      entries: [
        entry({
          key: "public_base_url",
          label: "Public base URL",
          value: "https://mcp.example.test",
          section: "general",
          section_label: "General",
        }),
        entry({
          key: "session_cookie_secure",
          label: "Session cookie secure",
          type: "bool",
          value: false,
          section: "general",
          section_label: "General",
        }),
      ],
    });
    render(<SettingsPage />);

    expect(
      await screen.findByText(/public_base_url uses HTTPS but the session cookie is not Secure/),
    ).toBeInTheDocument();
  });

  it("has no serious axe violations", async () => {
    renderGrouped({ authMode: "oauth2", secretConfigured: true });
    await screen.findByRole("button", { name: "Provider connection" });
    await expectNoSeriousAxeViolations(document.body);
  });
});
