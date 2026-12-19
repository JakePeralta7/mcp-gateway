import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "../../api/client";
import type { ConfigListOut } from "../../api/types";
import { SetupPage } from "./setup-page";

const mocks = vi.hoisted(() => ({
  configData: { revision: 7, sections: [], section_labels: {}, wizard_groups: [], entries: [] },
  navigate: vi.fn(),
  bootstrapMutate: vi.fn(),
  completeMutate: vi.fn(),
  updateMutate: vi.fn(),
  setSecretMutate: vi.fn(),
  configRefetch: vi.fn(),
  statusRefetch: vi.fn(),
  bootstrapStatusRefetch: vi.fn(),
  setupStatus: {
    isLoading: false,
    isError: false,
    error: null,
    data: { needs_admin: true, setup_completed: false },
    refetch: vi.fn(),
  },
  bootstrapStatus: {
    data: { needs_bootstrap: true, setup_completed: false, token_required: true },
    refetch: vi.fn(),
  },
  me: { isLoading: false, data: null },
  config: {
    data: {
      revision: 7,
      sections: [],
      section_labels: {},
      wizard_groups: [],
      entries: [],
    } as ConfigListOut,
    isLoading: false,
    isError: false,
    error: null,
    refetch: vi.fn(),
  },
}));

const CONFIG_DATA: ConfigListOut = mocks.configData;

vi.mock("../../api/hooks", () => ({
  QUERY_KEYS: {
    setupStatus: ["setup", "status"],
    bootstrapStatus: ["bootstrap", "status"],
    config: ["config"],
  },
  useSetupStatus: () => mocks.setupStatus,
  useBootstrapStatus: () => mocks.bootstrapStatus,
  useMe: () => mocks.me,
  useBootstrap: () => ({ mutateAsync: mocks.bootstrapMutate, isPending: false }),
  useCompleteSetup: () => ({ mutateAsync: mocks.completeMutate, isPending: false }),
  useConfig: () => mocks.config,
  useUpdateConfig: () => ({ mutateAsync: mocks.updateMutate, isPending: false }),
  useSetConfigSecret: () => ({ mutateAsync: mocks.setSecretMutate, isPending: false }),
}));

vi.mock("@tanstack/react-router", () => ({
  Navigate: ({ to }: { to: string }) => <span data-testid="navigate">{to}</span>,
  useNavigate: () => mocks.navigate,
}));

function renderSetupPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <SetupPage />
    </QueryClientProvider>,
  );
}

const VALID_PASSWORD = "correct-horse-battery-staple";

function fillAdminStep(overrides: { token?: string; password?: string } = {}) {
  const token = overrides.token ?? "test-setup-token";
  const password = overrides.password ?? VALID_PASSWORD;
  fireEvent.change(screen.getByLabelText("Username"), { target: { value: "operator" } });
  fireEvent.change(screen.getByLabelText("Password"), { target: { value: password } });
  fireEvent.change(screen.getByLabelText("Confirm password"), { target: { value: password } });
  fireEvent.change(screen.getByLabelText("Setup token"), { target: { value: token } });
}

beforeEach(() => {
  document.title = "";
  mocks.setupStatus.data = { needs_admin: true, setup_completed: false };
  mocks.setupStatus.refetch = mocks.statusRefetch;
  mocks.bootstrapStatus.data = {
    needs_bootstrap: true,
    setup_completed: false,
    token_required: true,
  };
  mocks.bootstrapStatus.refetch = mocks.bootstrapStatusRefetch;
  mocks.me = { isLoading: false, data: null };
  mocks.config.data = CONFIG_DATA;
  mocks.config.refetch = mocks.configRefetch;
  mocks.bootstrapMutate.mockResolvedValue({
    id: 1,
    username: "operator",
    created_at: "2026-12-13T00:00:00Z",
  });
  mocks.updateMutate.mockResolvedValue({
    revision: 8,
    applied: [],
    applied_now: [],
    restart_required: [],
  });
  mocks.setSecretMutate.mockResolvedValue({
    revision: 8,
    applied: [],
    applied_now: [],
    restart_required: [],
  });
  mocks.completeMutate.mockResolvedValue({ revision: 8 });
  mocks.statusRefetch.mockResolvedValue({});
  mocks.bootstrapStatusRefetch.mockResolvedValue({});
  mocks.configRefetch.mockResolvedValue({ data: CONFIG_DATA });
});

describe("SetupPage admin step", () => {
  it("renders the setup token field with the log-line hint and the 15-character password hint", () => {
    renderSetupPage();

    const tokenInput = screen.getByLabelText("Setup token");
    expect(tokenInput).toBeInTheDocument();
    expect(screen.getByText(/docker compose logs app \| grep setup_token=/)).toBeInTheDocument();
    expect(screen.getByText("At least 15 characters")).toBeInTheDocument();
    expect(screen.getByText("Step 1 of 3")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Create admin account" })).toBeInTheDocument();
  });

  it("requires the setup token client-side without spending a bootstrap attempt", async () => {
    renderSetupPage();
    fillAdminStep({ token: "" });

    fireEvent.click(screen.getByRole("button", { name: "Create admin account" }));

    expect(
      await screen.findByRole("link", { name: "Setup token is required." }),
    ).toBeInTheDocument();
    expect(mocks.bootstrapMutate).not.toHaveBeenCalled();
    await waitFor(() => expect(document.title).toContain("Error:"));
  });

  it("rejects passwords shorter than 15 characters client-side", async () => {
    renderSetupPage();
    fillAdminStep({ password: "fourteen-chars" });

    fireEvent.click(screen.getByRole("button", { name: "Create admin account" }));

    expect(
      await screen.findByRole("link", { name: "Password must be at least 15 characters." }),
    ).toBeInTheDocument();
    expect(mocks.bootstrapMutate).not.toHaveBeenCalled();
  });

  it("maps a 403 invalid_setup_token response onto the setup token field", async () => {
    mocks.bootstrapMutate.mockRejectedValue(
      new ApiError({ status: 403, message: "invalid_setup_token" }),
    );
    renderSetupPage();
    fillAdminStep();

    fireEvent.click(screen.getByRole("button", { name: "Create admin account" }));

    const link = await screen.findByRole("link", { name: /setup token isn't valid/i });
    fireEvent.click(link);
    expect(document.activeElement).toBe(screen.getByLabelText("Setup token"));
  });

  it("maps a canonical 422 password-policy error onto the password field", async () => {
    mocks.bootstrapMutate.mockRejectedValue(
      new ApiError({
        status: 422,
        title: "Unprocessable Entity",
        message: "Unprocessable Entity",
        errors: [
          {
            field: "body.password",
            code: "value_error",
            detail:
              "Value error, Password must be at least 15 characters and must not be a common or blocklisted password.",
          },
        ],
      }),
    );
    renderSetupPage();
    fillAdminStep();

    fireEvent.click(screen.getByRole("button", { name: "Create admin account" }));

    const link = await screen.findByRole("link", {
      name: /Password must be at least 15 characters/,
    });
    fireEvent.click(link);
    expect(document.activeElement).toBe(screen.getByLabelText("Password"));
  });

  it("does not map a non-password 422 onto the password field", async () => {
    mocks.bootstrapMutate.mockRejectedValue(
      new ApiError({
        status: 422,
        title: "Unprocessable Entity",
        message: "Unprocessable Entity",
        errors: [{ field: "body.username", code: "value_error", detail: "Username is invalid." }],
      }),
    );
    renderSetupPage();
    fillAdminStep();

    fireEvent.click(screen.getByRole("button", { name: "Create admin account" }));

    expect(
      await screen.findByText(
        "The request could not be completed. Check your input and try again.",
      ),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("link", { name: /Password must be at least 15 characters/ }),
    ).not.toBeInTheDocument();
  });

  it("maps a 422 whose canonical string detail names the password policy", async () => {
    mocks.bootstrapMutate.mockRejectedValue(
      new ApiError({
        status: 422,
        title: "Unprocessable Entity",
        detail:
          "Password must be at least 15 characters and must not be a common or blocklisted password.",
      }),
    );
    renderSetupPage();
    fillAdminStep();

    fireEvent.click(screen.getByRole("button", { name: "Create admin account" }));

    const link = await screen.findByRole("link", {
      name: /Password must be at least 15 characters/,
    });
    fireEvent.click(link);
    expect(document.activeElement).toBe(screen.getByLabelText("Password"));
  });

  it("ignores a legacy array detail on a 422", async () => {
    mocks.bootstrapMutate.mockRejectedValue(
      new ApiError({
        status: 422,
        title: "Unprocessable Entity",
        message: "Unprocessable Entity",
        body: [{ loc: ["body", "password"], msg: "Password must be at least 15 characters." }],
      }),
    );
    renderSetupPage();
    fillAdminStep();

    fireEvent.click(screen.getByRole("button", { name: "Create admin account" }));

    expect(
      await screen.findByText(
        "The request could not be completed. Check your input and try again.",
      ),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("link", { name: /Password must be at least 15 characters/ }),
    ).not.toBeInTheDocument();
  });

  it("submits via form submit (Enter) with the setup token in the bootstrap payload", async () => {
    renderSetupPage();
    fillAdminStep({ token: "  minted-token  " });

    const form = screen.getByLabelText("Username").closest("form");
    expect(form).not.toBeNull();
    fireEvent.submit(form as HTMLFormElement);

    await waitFor(() => expect(mocks.bootstrapMutate).toHaveBeenCalledTimes(1));
    expect(mocks.bootstrapMutate).toHaveBeenCalledWith({
      username: "operator",
      password: VALID_PASSWORD,
      setup_token: "minted-token",
    });
    // Session-on-bootstrap continuation: straight to the configuration step.
    expect(await screen.findByText("Step 2 of 3")).toBeInTheDocument();
  });
});

describe("SetupPage step flow", () => {
  it("walks config -> finish and navigates home on completion", async () => {
    renderSetupPage();
    fillAdminStep();

    fireEvent.click(screen.getByRole("button", { name: "Create admin account" }));
    expect(
      await screen.findByRole("heading", { name: "Configure the gateway" }),
    ).toBeInTheDocument();
    // Step change moves focus to the new step heading.
    await waitFor(() =>
      expect(document.activeElement).toBe(
        screen.getByRole("heading", { name: "Configure the gateway" }),
      ),
    );

    fireEvent.click(screen.getByRole("button", { name: "Save and continue" }));
    expect(await screen.findByText("Step 3 of 3")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Ready to go" })).toBeInTheDocument();
    expect(mocks.updateMutate).toHaveBeenCalledWith({ changes: {}, expected_revision: 7 });

    fireEvent.click(screen.getByRole("button", { name: "Finish setup" }));
    await waitFor(() => expect(mocks.navigate).toHaveBeenCalledWith({ to: "/" }));
    expect(mocks.completeMutate).toHaveBeenCalledWith({ expected_revision: 8 });
  });

  it("returns to configuration with the fresh revision when completion conflicts", async () => {
    mocks.completeMutate.mockRejectedValue(
      new ApiError({ status: 409, message: "revision_conflict" }),
    );
    mocks.configRefetch.mockResolvedValue({ data: { ...CONFIG_DATA, revision: 9 } });
    renderSetupPage();
    fillAdminStep();

    fireEvent.click(screen.getByRole("button", { name: "Create admin account" }));
    await screen.findByRole("heading", { name: "Configure the gateway" });
    fireEvent.click(screen.getByRole("button", { name: "Save and continue" }));
    await screen.findByText("Step 3 of 3");

    fireEvent.click(screen.getByRole("button", { name: "Finish setup" }));

    expect(
      await screen.findByRole("heading", { name: "Configure the gateway" }),
    ).toBeInTheDocument();
    expect(
      await screen.findByText(
        "Setup state changed elsewhere. Review the latest values and finish again.",
      ),
    ).toBeInTheDocument();
    expect(screen.getByText(/revision 9/i)).toBeInTheDocument();
  });
});

describe("SetupPage completion branch", () => {
  it("shows the completion panel with an Open mcp-gateway call to action", async () => {
    mocks.setupStatus.data = { needs_admin: false, setup_completed: true };
    (mocks.me as { data: unknown }).data = {
      id: 1,
      username: "operator",
      role: "admin",
      created_at: "2026-12-13T00:00:00Z",
    };
    renderSetupPage();

    expect(
      await screen.findByRole("heading", { name: "mcp-gateway is ready" }),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Open mcp-gateway" }));
    expect(mocks.navigate).toHaveBeenCalledWith({ to: "/" });
  });
});
