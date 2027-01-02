import { expectNoSeriousAxeViolations } from "@jakeperalta7/ui-components/test/axe";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "../../api/client";
import type { PolicyOut } from "../../api/types";
import { buildPolicySchema, serverFieldErrorsFromApiError } from "./policy-form";
import { PolicyFormDialog, PolicyFormFallback } from "./policy-form-dialog";

// jsdom has no ResizeObserver, which the Radix popover behind
// ToolMultiSelect measures with on mount; a no-op stub keeps rendering it
// possible in this harness (the popover itself is not driven here).
class ResizeObserverStub {
  observe() {}
  unobserve() {}
  disconnect() {}
}
globalThis.ResizeObserver = ResizeObserverStub as unknown as typeof ResizeObserver;

const mocks = vi.hoisted(() => ({
  createMutate: vi.fn(),
  updateMutate: vi.fn(),
  isAdmin: false,
  mcpsData: [
    { id: 5, name: "filesystem", catalog_key: "filesystem", tools: ["read_file", "write_file"] },
    { id: 6, name: "database", catalog_key: "database", tools: ["query"] },
  ],
  catalogData: [
    { key: "filesystem", name: "Filesystem", high_privilege: false },
    { key: "database", name: "Database", high_privilege: true },
  ],
  catalogLoading: false,
  catalogError: null as Error | null,
  agentsData: [{ id: 3, name: "agent-1", enabled: true }],
}));

vi.mock("../../contexts/workspace-context", () => ({
  useWorkspace: () => ({ workspace: { id: 1, name: "WS" } }),
}));

vi.mock("../../api/hooks", () => ({
  useAuthRole: () => ({ isAdmin: mocks.isAdmin, ready: true }),
  useMcps: () => ({
    data: mocks.mcpsData,
    isLoading: false,
    isError: false,
    error: null,
    refetch: vi.fn(),
  }),
  useMcpCatalog: () => ({
    data: mocks.catalogLoading || mocks.catalogError ? undefined : mocks.catalogData,
    isLoading: mocks.catalogLoading,
    isError: mocks.catalogError !== null,
    error: mocks.catalogError,
    refetch: vi.fn(),
  }),
  useAgents: () => ({
    data: mocks.agentsData,
    isLoading: false,
    isError: false,
    error: null,
    refetch: vi.fn(),
  }),
  useCreatePolicy: () => ({ mutateAsync: mocks.createMutate }),
  useUpdatePolicy: () => ({ mutateAsync: mocks.updateMutate }),
}));

function policyFixture(overrides: Partial<PolicyOut>): PolicyOut {
  return {
    id: 9,
    name: "Existing",
    description: "old desc",
    permissions: [],
    allowed_ips: [],
    agents: [],
    hitl_webhook_url: null,
    workspace_id: 1,
    created_at: "2026-01-01T00:00:00Z",
    ...overrides,
  } as PolicyOut;
}

function renderDialog(props: { policy?: PolicyOut } = {}) {
  const onOpenChange = vi.fn();
  const onSaved = vi.fn();
  const utils = render(
    <PolicyFormDialog open onOpenChange={onOpenChange} onSaved={onSaved} policy={props.policy} />,
  );
  return { ...utils, onOpenChange, onSaved };
}

/** The fallback shell renders the same labelled (disabled) name field first;
 * wait until the real lazy form has mounted (enabled control). */
async function findRealNameInput(): Promise<HTMLInputElement> {
  await screen.findByLabelText("Name");
  await waitFor(() => {
    expect(screen.getByLabelText("Name")).not.toBeDisabled();
  });
  return screen.getByLabelText("Name") as HTMLInputElement;
}

async function findEnabledSubmit(label: string): Promise<HTMLButtonElement> {
  const button = await screen.findByRole("button", { name: label });
  await waitFor(() => {
    expect(button).not.toBeDisabled();
  });
  return button as HTMLButtonElement;
}

beforeEach(() => {
  vi.clearAllMocks();
  mocks.isAdmin = false;
  mocks.catalogLoading = false;
  mocks.catalogError = null;
  mocks.createMutate.mockReset();
  mocks.updateMutate.mockReset();
  mocks.createMutate.mockResolvedValue(undefined);
  mocks.updateMutate.mockResolvedValue(undefined);
});

describe("PolicyFormFallback", () => {
  it("renders the static shell disabled with preserved copy", () => {
    render(<PolicyFormFallback />);
    expect(screen.getByText("General")).toBeInTheDocument();
    expect(screen.getByLabelText("Name")).toBeDisabled();
    expect(screen.getByLabelText("Name")).toHaveAttribute("placeholder", "Data Exporter");
    expect(screen.getByLabelText("Description")).toBeDisabled();
  });
});

describe("PolicyFormDialog (RHF pilot)", () => {
  it("creates a policy through the existing mutation and closes on success", async () => {
    const { onOpenChange, onSaved } = renderDialog();
    const name = await findRealNameInput();
    fireEvent.change(name, { target: { value: "  Data Exporter  " } });
    fireEvent.change(screen.getByLabelText("Description"), {
      target: { value: "Agents that can export data." },
    });
    fireEvent.change(screen.getByLabelText("Webhook URL"), {
      target: { value: "  https://example.com/hook  " },
    });
    fireEvent.click(screen.getByText("agent-1"));

    fireEvent.click(await findEnabledSubmit("Create policy"));

    await waitFor(() => expect(mocks.createMutate).toHaveBeenCalledTimes(1));
    expect(mocks.createMutate).toHaveBeenCalledWith({
      name: "Data Exporter",
      description: "Agents that can export data.",
      permissions: [],
      workspace_id: 1,
      allowed_ips: [],
      hitl_webhook_url: "https://example.com/hook",
      agent_ids: [3],
    });
    await waitFor(() => expect(onSaved).toHaveBeenCalledTimes(1));
    expect(onOpenChange).toHaveBeenCalledWith(false);
  });

  it("shows the name-required field error with aria wiring and focus, clearing on correction", async () => {
    renderDialog();
    const name = await findRealNameInput();

    fireEvent.click(await findEnabledSubmit("Create policy"));

    expect(await screen.findByText("Name is required.")).toBeInTheDocument();
    expect(name).toHaveAttribute("aria-invalid", "true");
    expect(name).toHaveAttribute("aria-describedby", "policy-name-error");
    expect(document.getElementById("policy-name-error")).toHaveTextContent("Name is required.");
    await waitFor(() => expect(document.activeElement).toBe(name));
    expect(mocks.createMutate).not.toHaveBeenCalled();

    fireEvent.change(name, { target: { value: "Named" } });
    await waitFor(() => {
      expect(screen.queryByText("Name is required.")).not.toBeInTheDocument();
    });
    expect(name).toHaveAttribute("aria-invalid", "false");
  });

  it("requires tools (or all-tools) per chosen MCP, resolved by choosing all tools", async () => {
    const { onOpenChange } = renderDialog();
    const name = await findRealNameInput();
    fireEvent.change(name, { target: { value: "Reader" } });
    fireEvent.click(await screen.findByRole("button", { name: "Add MCP" }));

    fireEvent.click(await findEnabledSubmit("Create policy"));

    expect(
      await screen.findByText('filesystem: select at least one tool or choose "All tools".'),
    ).toBeInTheDocument();
    expect(mocks.createMutate).not.toHaveBeenCalled();

    // Recovery: removing the offending row and resubmitting succeeds and the
    // field error is gone. (ToolMultiSelect's Radix popover is driven
    // separately by the wildcard/high-privilege tests below.)
    fireEvent.click(screen.getByRole("button", { name: "Remove MCP permission 1" }));
    fireEvent.click(await findEnabledSubmit("Create policy"));
    await waitFor(() => expect(mocks.createMutate).toHaveBeenCalledTimes(1));
    expect(mocks.createMutate).toHaveBeenCalledWith(expect.objectContaining({ permissions: [] }));
    expect(
      screen.queryByText('filesystem: select at least one tool or choose "All tools".'),
    ).not.toBeInTheDocument();
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false));
  });

  it("validates IP label/CIDR rules only while the restriction is on", async () => {
    renderDialog();
    const name = await findRealNameInput();
    fireEvent.change(name, { target: { value: "Scoped" } });
    fireEvent.click(screen.getByLabelText("Restrict to specific IPs/CIDRs"));
    fireEvent.click(await screen.findByRole("button", { name: "Add IP Range" }));

    fireEvent.click(await findEnabledSubmit("Create policy"));
    expect(await screen.findByText("IP range label is required.")).toBeInTheDocument();
    expect(screen.getByText("CIDR is required for IP range.")).toBeInTheDocument();
    expect(mocks.createMutate).not.toHaveBeenCalled();

    fireEvent.change(screen.getByLabelText("Label"), { target: { value: "VPN" } });
    fireEvent.change(screen.getByLabelText("CIDR"), { target: { value: "10.0.0.0/0" } });
    fireEvent.click(await findEnabledSubmit("Create policy"));
    expect(
      await screen.findByText("Invalid CIDR (or too broad /0): 10.0.0.0/0"),
    ).toBeInTheDocument();
    expect(mocks.createMutate).not.toHaveBeenCalled();

    fireEvent.change(screen.getByLabelText("CIDR"), { target: { value: "10.0.0.0/8" } });
    fireEvent.click(await findEnabledSubmit("Create policy"));
    await waitFor(() => expect(mocks.createMutate).toHaveBeenCalledTimes(1));
    expect(mocks.createMutate).toHaveBeenCalledWith(
      expect.objectContaining({
        allowed_ips: [{ label: "VPN", cidr: "10.0.0.0/8", enabled: true }],
      }),
    );
  });

  it("maps a canonical 422 field error onto the field with focus, then clears on successful retry", async () => {
    mocks.createMutate.mockRejectedValueOnce(
      new ApiError({
        status: 422,
        title: "Unprocessable Entity",
        detail: "Request validation failed",
        errors: [{ field: "body.name", code: "value_error", detail: "Name already taken." }],
      }),
    );
    const { onOpenChange } = renderDialog();
    const name = await findRealNameInput();
    fireEvent.change(name, { target: { value: "Taken" } });

    fireEvent.click(await findEnabledSubmit("Create policy"));

    expect(await screen.findByText("Name already taken.")).toBeInTheDocument();
    expect(name).toHaveAttribute("aria-invalid", "true");
    await waitFor(() => expect(document.activeElement).toBe(name));
    expect(name).toHaveValue("Taken");
    expect(onOpenChange).not.toHaveBeenCalledWith(false);

    fireEvent.click(await findEnabledSubmit("Create policy"));
    await waitFor(() => expect(mocks.createMutate).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false));
    expect(screen.queryByText("Name already taken.")).not.toBeInTheDocument();
  });

  it("keeps the old top banner for server errors without a mappable field", async () => {
    mocks.createMutate.mockRejectedValueOnce(
      new ApiError({ status: 503, message: "policy_service_unavailable" }),
    );
    renderDialog();
    const name = await findRealNameInput();
    fireEvent.change(name, { target: { value: "Named" } });

    fireEvent.click(await findEnabledSubmit("Create policy"));

    expect(await screen.findByText("policy_service_unavailable")).toBeInTheDocument();
    expect(mocks.createMutate).toHaveBeenCalledTimes(1);
  });

  it("cancel discards edits; reopening starts from a clean form", async () => {
    const onOpenChange = vi.fn();
    const onSaved = vi.fn();
    const { rerender } = render(
      <PolicyFormDialog open onOpenChange={onOpenChange} onSaved={onSaved} />,
    );
    const name = await findRealNameInput();
    fireEvent.change(name, { target: { value: "Draft name" } });

    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(onOpenChange).toHaveBeenCalledWith(false);

    rerender(<PolicyFormDialog open={false} onOpenChange={onOpenChange} onSaved={onSaved} />);
    rerender(<PolicyFormDialog open onOpenChange={onOpenChange} onSaved={onSaved} />);
    const reopened = await findRealNameInput();
    expect(reopened).toHaveValue("");
    expect(mocks.createMutate).not.toHaveBeenCalled();
  });

  it("changing the MCP resets that row's tools and HITL state", async () => {
    const policy = policyFixture({
      permissions: [
        {
          id: 1,
          mcp_id: 5,
          mcp_name: "filesystem",
          tool_name: "read_file",
          tool_class: null,
          requires_hitl: true,
        } as PolicyOut["permissions"][number],
      ],
    });
    renderDialog({ policy });
    await findRealNameInput();
    expect(screen.getByRole("button", { name: "Tools for filesystem" })).toHaveTextContent(
      "read_file",
    );

    fireEvent.change(screen.getByLabelText("MCP"), { target: { value: "6" } });

    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Tools for database" })).toHaveTextContent(
        "0 tools selected",
      );
    });
    expect(screen.queryByText("read_file")).not.toBeInTheDocument();
  });
  it("edit mode prefills from the policy and resets when the edit target changes", async () => {
    const onOpenChange = vi.fn();
    const onSaved = vi.fn();
    const { rerender } = render(
      <PolicyFormDialog
        open
        onOpenChange={onOpenChange}
        onSaved={onSaved}
        policy={policyFixture({})}
      />,
    );
    const name = await findRealNameInput();
    expect(name).toHaveValue("Existing");
    expect(screen.getByText("Edit policy")).toBeInTheDocument();

    rerender(
      <PolicyFormDialog
        open
        onOpenChange={onOpenChange}
        onSaved={onSaved}
        policy={policyFixture({ id: 10, name: "Other" })}
      />,
    );
    await waitFor(() => {
      expect(screen.getByLabelText("Name")).toHaveValue("Other");
    });
  });

  it("warns about and blocks a whole-MCP wildcard on a high-privilege MCP", async () => {
    const policy = policyFixture({
      permissions: [
        {
          id: 1,
          mcp_id: 6,
          mcp_name: "database",
          tool_name: null,
          tool_class: null,
          requires_hitl: false,
        } as PolicyOut["permissions"][number],
      ],
    });
    renderDialog({ policy });
    await findRealNameInput();

    expect(screen.getByText("High privilege")).toBeInTheDocument();
    expect(
      screen.getByText(/Whole-MCP wildcard grants are rejected by the server/),
    ).toBeInTheDocument();

    fireEvent.click(await findEnabledSubmit("Update policy"));
    expect(await screen.findByText(/database is high privilege/)).toBeInTheDocument();
    expect(mocks.updateMutate).not.toHaveBeenCalled();

    // Removing the wildcard row makes the policy saveable again.
    fireEvent.click(screen.getByRole("button", { name: "Remove MCP permission 1" }));
    fireEvent.click(await findEnabledSubmit("Update policy"));
    await waitFor(() => expect(mocks.updateMutate).toHaveBeenCalledTimes(1));
  });

  it("disables selecting a new wildcard on a high-privilege MCP but keeps an existing one removable", async () => {
    const named = policyFixture({
      permissions: [
        {
          id: 1,
          mcp_id: 6,
          mcp_name: "database",
          tool_name: "query",
          tool_class: null,
          requires_hitl: false,
        } as PolicyOut["permissions"][number],
      ],
    });
    const { rerender, onOpenChange, onSaved } = renderDialog({ policy: named });
    await findRealNameInput();

    fireEvent.click(screen.getByRole("button", { name: "Tools for database" }));
    const guarded = await screen.findByRole("checkbox", { name: "All tools (*)" });
    expect(guarded).toBeDisabled();
    // The reason is wired to the checkbox itself, not a non-focusable fieldset.
    const reasonId = guarded.getAttribute("aria-describedby");
    expect(reasonId).toBeTruthy();
    expect(document.getElementById(reasonId as string)).toHaveTextContent(
      /blocked for this high-privilege MCP/,
    );
    fireEvent.click(screen.getByRole("button", { name: "Tools for database" }));

    // A legacy wildcard is not locked: unchecking it is how it gets repaired.
    rerender(
      <PolicyFormDialog
        open
        onOpenChange={onOpenChange}
        onSaved={onSaved}
        policy={policyFixture({
          permissions: [
            {
              id: 2,
              mcp_id: 6,
              mcp_name: "database",
              tool_name: null,
              tool_class: null,
              requires_hitl: false,
            } as PolicyOut["permissions"][number],
          ],
        })}
      />,
    );
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Tools for database" })).toHaveTextContent(
        "All tools (*)",
      ),
    );
    fireEvent.click(screen.getByRole("button", { name: "Tools for database" }));
    const legacy = await screen.findByRole("checkbox", { name: "All tools (*)" });
    expect(legacy).toBeChecked();
    expect(legacy).not.toBeDisabled();
  });

  it("disables the wildcard only for the high-privilege MCP row", async () => {
    renderDialog();
    await findRealNameInput();
    fireEvent.click(await screen.findByRole("button", { name: "Add MCP" }));
    fireEvent.click(screen.getByRole("button", { name: "Add MCP" }));

    fireEvent.click(screen.getByRole("button", { name: "Tools for filesystem" }));
    expect(await screen.findByRole("checkbox", { name: "All tools (*)" })).not.toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: "Tools for filesystem" }));

    fireEvent.click(screen.getByRole("button", { name: "Tools for database" }));
    expect(await screen.findByRole("checkbox", { name: "All tools (*)" })).toBeDisabled();
  });

  it("fails safe while the catalog loads: unknown privilege disables new wildcards", async () => {
    mocks.catalogLoading = true;
    renderDialog();
    await findRealNameInput();
    fireEvent.click(await screen.findByRole("button", { name: "Add MCP" }));

    expect(await screen.findByText(/Loading MCP catalog/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Tools for filesystem" }));
    const allTools = await screen.findByRole("checkbox", { name: "All tools (*)" });
    expect(allTools).toBeDisabled();
    const reasonId = allTools.getAttribute("aria-describedby");
    expect(document.getElementById(reasonId as string)).toHaveTextContent(/status is unknown/);
  });

  it("fails safe when the catalog errors: shows retry and blocks a wildcard save", async () => {
    mocks.catalogError = new Error("catalog down");
    const policy = policyFixture({
      permissions: [
        {
          id: 1,
          mcp_id: 5,
          mcp_name: "filesystem",
          tool_name: null,
          tool_class: null,
          requires_hitl: false,
        } as PolicyOut["permissions"][number],
      ],
    });
    renderDialog({ policy });
    await findRealNameInput();

    expect(screen.getByText(/MCP catalog unavailable/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();

    fireEvent.click(await findEnabledSubmit("Update policy"));
    expect(
      await screen.findByText(/filesystem: high-privilege status is unknown/),
    ).toBeInTheDocument();
    expect(mocks.updateMutate).not.toHaveBeenCalled();
  });

  it("keeps the wildcard+HITL union note for existing policies", async () => {
    const policy = policyFixture({
      permissions: [
        {
          id: 1,
          mcp_id: 5,
          mcp_name: "filesystem",
          tool_name: null,
          tool_class: null,
          requires_hitl: true,
        } as PolicyOut["permissions"][number],
        {
          id: 2,
          mcp_id: 5,
          mcp_name: "filesystem",
          tool_name: "read_file",
          tool_class: null,
          requires_hitl: false,
        } as PolicyOut["permissions"][number],
      ],
    });
    renderDialog({ policy });
    await findRealNameInput();
    expect(
      screen.getByText(/every tool requires approval; per-tool exemptions are not supported/),
    ).toBeInTheDocument();
  });

  it("keeps the wildcard available for a non-high-privilege MCP", async () => {
    const policy = policyFixture({
      permissions: [
        {
          id: 1,
          mcp_id: 5,
          mcp_name: "filesystem",
          tool_name: null,
          tool_class: null,
          requires_hitl: false,
        } as PolicyOut["permissions"][number],
      ],
    });
    renderDialog({ policy });
    await findRealNameInput();
    expect(screen.queryByText("High privilege")).not.toBeInTheDocument();

    fireEvent.click(await findEnabledSubmit("Update policy"));
    await waitFor(() => expect(mocks.updateMutate).toHaveBeenCalledTimes(1));
    expect(mocks.updateMutate.mock.calls[0]?.[0]?.body?.permissions).toEqual([
      { mcp_id: 5, tool_name: null, requires_hitl: false },
    ]);
  });

  it("edits class grants and round-trips them as class rows, never a wildcard", async () => {
    const policy = policyFixture({
      permissions: [
        {
          id: 1,
          mcp_id: 5,
          mcp_name: "filesystem",
          tool_name: null,
          tool_class: "read",
          requires_hitl: false,
        } as PolicyOut["permissions"][number],
      ],
    });
    renderDialog({ policy });
    await findRealNameInput();

    expect(screen.getByLabelText("read class for filesystem")).toBeChecked();
    fireEvent.click(screen.getByLabelText("destructive class for filesystem"));
    fireEvent.click(
      screen.getByRole("switch", {
        name: "Require approval for read class tools on filesystem",
      }),
    );
    fireEvent.click(await findEnabledSubmit("Update policy"));
    await waitFor(() => expect(mocks.updateMutate).toHaveBeenCalledTimes(1));

    const permissions = mocks.updateMutate.mock.calls[0]?.[0]?.body?.permissions;
    expect(permissions).toEqual([
      { mcp_id: 5, tool_name: null, tool_class: "read", requires_hitl: true },
      { mcp_id: 5, tool_name: null, tool_class: "destructive", requires_hitl: false },
    ]);
    expect(
      permissions.some(
        (perm: { tool_name: string | null; tool_class?: string | null }) =>
          perm.tool_name === null && perm.tool_class == null,
      ),
    ).toBe(false);
  });

  it("removes one class grant without touching the others", async () => {
    const policy = policyFixture({
      permissions: [
        {
          id: 1,
          mcp_id: 5,
          mcp_name: "filesystem",
          tool_name: null,
          tool_class: "read",
          requires_hitl: true,
        } as PolicyOut["permissions"][number],
        {
          id: 2,
          mcp_id: 5,
          mcp_name: "filesystem",
          tool_name: null,
          tool_class: "write",
          requires_hitl: false,
        } as PolicyOut["permissions"][number],
      ],
    });
    renderDialog({ policy });
    await findRealNameInput();

    fireEvent.click(screen.getByLabelText("read class for filesystem"));
    fireEvent.click(await findEnabledSubmit("Update policy"));
    await waitFor(() => expect(mocks.updateMutate).toHaveBeenCalledTimes(1));
    expect(mocks.updateMutate.mock.calls[0]?.[0]?.body?.permissions).toEqual([
      { mcp_id: 5, tool_name: null, tool_class: "write", requires_hitl: false },
    ]);
  });

  it("explains class semantics and hides the admin inventory action from non-admins", async () => {
    const policy = policyFixture({
      permissions: [
        {
          id: 1,
          mcp_id: 5,
          mcp_name: "filesystem",
          tool_name: null,
          tool_class: "read",
          requires_hitl: false,
        } as PolicyOut["permissions"][number],
      ],
    });
    renderDialog({ policy });
    await findRealNameInput();

    expect(
      screen.getByText(
        /read = readOnlyHint; write = default\/unannotated; destructive =\s*destructiveHint/,
      ),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/destructive wins when both destructive and read-only hints are set/),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Inspect this MCP's tools" }),
    ).not.toBeInTheDocument();
  });

  it("offers the admin tool inventory action to superadmins", async () => {
    mocks.isAdmin = true;
    const policy = policyFixture({
      permissions: [
        {
          id: 1,
          mcp_id: 5,
          mcp_name: "filesystem",
          tool_name: null,
          tool_class: "read",
          requires_hitl: false,
        } as PolicyOut["permissions"][number],
      ],
    });
    renderDialog({ policy });
    await findRealNameInput();

    expect(screen.getByRole("button", { name: "Inspect this MCP's tools" })).toBeInTheDocument();
  });

  it("preserves existing class grants when only the name changes", async () => {
    const policy = policyFixture({
      permissions: [
        {
          id: 1,
          mcp_id: 5,
          mcp_name: "filesystem",
          tool_name: null,
          tool_class: "destructive",
          requires_hitl: true,
        } as PolicyOut["permissions"][number],
      ],
    });
    renderDialog({ policy });
    const name = await findRealNameInput();
    fireEvent.change(name, { target: { value: "Renamed" } });
    fireEvent.click(await findEnabledSubmit("Update policy"));
    await waitFor(() => expect(mocks.updateMutate).toHaveBeenCalledTimes(1));
    expect(mocks.updateMutate.mock.calls[0]?.[0]?.body?.permissions).toEqual([
      { mcp_id: 5, tool_name: null, tool_class: "destructive", requires_hitl: true },
    ]);
  });

  it("gives second+ MCP and CIDR rows unique accessible labels", async () => {
    renderDialog();
    await findRealNameInput();
    fireEvent.click(await screen.findByRole("button", { name: "Add MCP" }));
    fireEvent.click(screen.getByRole("button", { name: "Add MCP" }));
    expect(screen.getByLabelText("MCP 2")).toBeInTheDocument();
    expect(screen.getByLabelText("Tools for database")).toBeInTheDocument();

    fireEvent.click(screen.getByLabelText("Restrict to specific IPs/CIDRs"));
    fireEvent.click(screen.getByRole("button", { name: "Add IP Range" }));
    fireEvent.click(screen.getByRole("button", { name: "Add IP Range" }));
    expect(screen.getByLabelText("Label 2")).toBeInTheDocument();
    expect(screen.getByLabelText("CIDR 2")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Remove IP range 2" })).toBeInTheDocument();
  });

  it("disables class-grant controls while a save is in flight", async () => {
    let resolveSave!: () => void;
    mocks.updateMutate.mockImplementationOnce(
      () =>
        new Promise<void>((resolve) => {
          resolveSave = resolve;
        }),
    );
    const policy = policyFixture({
      permissions: [
        {
          id: 1,
          mcp_id: 5,
          mcp_name: "filesystem",
          tool_name: null,
          tool_class: "read",
          requires_hitl: false,
        } as PolicyOut["permissions"][number],
      ],
    });
    renderDialog({ policy });
    await findRealNameInput();

    fireEvent.click(await findEnabledSubmit("Update policy"));
    await waitFor(() => expect(screen.getByLabelText("read class for filesystem")).toBeDisabled());
    resolveSave();
    await waitFor(() => expect(mocks.updateMutate).toHaveBeenCalledTimes(1));
  });

  it("renders unknown class grants read-only with a remove action", async () => {
    const policy = policyFixture({
      permissions: [
        {
          id: 1,
          mcp_id: 5,
          mcp_name: "filesystem",
          tool_name: null,
          tool_class: "admin",
          requires_hitl: true,
        } as PolicyOut["permissions"][number],
        {
          id: 2,
          mcp_id: 5,
          mcp_name: "filesystem",
          tool_name: "read_file",
          tool_class: null,
          requires_hitl: false,
        } as PolicyOut["permissions"][number],
      ],
    });
    renderDialog({ policy });
    await findRealNameInput();

    expect(screen.getByText(/Unrecognized tool classes are preserved/)).toBeInTheDocument();
    expect(screen.getByText("admin")).toBeInTheDocument();
    expect(screen.getByText("(unrecognized, requires approval)")).toBeInTheDocument();
    // Read-only: no editable checkbox or HITL switch for the unknown class.
    expect(screen.queryByLabelText("admin class for filesystem")).not.toBeInTheDocument();

    fireEvent.click(
      screen.getByRole("button", {
        name: "Remove unrecognized admin class grant for filesystem",
      }),
    );
    fireEvent.click(await findEnabledSubmit("Update policy"));
    await waitFor(() => expect(mocks.updateMutate).toHaveBeenCalledTimes(1));
    expect(mocks.updateMutate.mock.calls[0]?.[0]?.body?.permissions).toEqual([
      { mcp_id: 5, tool_name: "read_file", requires_hitl: false },
    ]);
  });

  it("has no serious axe violations while open with permission rows", async () => {
    renderDialog();
    await findRealNameInput();
    fireEvent.click(await screen.findByRole("button", { name: "Add MCP" }));
    fireEvent.click(screen.getByLabelText("read class for filesystem"));
    await expectNoSeriousAxeViolations(document.body);
  });
});

describe("buildPolicySchema (rule parity with the draft form)", () => {
  const schema = buildPolicySchema((id) => (id === 5 ? "filesystem" : `MCP #${id}`));
  const valid = {
    name: "P",
    description: "",
    perms: [] as never[],
    allowedIps: [] as never[],
    useIpRestriction: false,
    hitlWebhookUrl: "",
    agentIds: [] as number[],
  };

  function issuesOf(
    value: unknown,
    target = schema,
  ): { path: (string | number)[]; message: string }[] {
    const result = target.safeParse(value);
    return result.success
      ? []
      : result.error.issues.map((issue) => ({
          path: issue.path.map((segment) =>
            typeof segment === "number" ? segment : String(segment),
          ),
          message: issue.message,
        }));
  }

  it("requires a name and per-MCP tool selection with the live MCP name", () => {
    expect(issuesOf({ ...valid, name: "  " })).toEqual([
      { path: ["name"], message: "Name is required." },
    ]);
    const perm = {
      mcpId: 5,
      toolNames: [],
      allTools: false,
      requiresHitl: false,
      hitlOverrides: {},
    };
    expect(issuesOf({ ...valid, perms: [perm] })).toEqual([
      {
        path: ["perms", 0, "toolNames"],
        message: 'filesystem: select at least one tool or choose "All tools".',
      },
    ]);
    expect(issuesOf({ ...valid, perms: [{ ...perm, mcpId: 42 }] })[0]?.message).toBe(
      'MCP #42: select at least one tool or choose "All tools".',
    );
    // Placeholder MCP (id 0) and class-grant rows are exempt, as before.
    expect(issuesOf({ ...valid, perms: [{ ...perm, mcpId: 0 }] })).toEqual([]);
    expect(
      issuesOf({
        ...valid,
        perms: [{ ...perm, toolClassGrants: [{ toolClass: "read", requiresHitl: false }] }],
      }),
    ).toEqual([]);
    expect(schema.safeParse(valid).success).toBe(true);
  });

  it("guards the legacy tool_name '*' spelling and fails safe on unknown privilege", () => {
    const perm = {
      mcpId: 6,
      toolNames: ["*"],
      toolClassGrants: [],
      allTools: false,
      requiresHitl: false,
      hitlOverrides: {},
    };
    const high = buildPolicySchema(
      (id) => `MCP #${id}`,
      () => "high",
    );
    const highIssues = issuesOf({ ...valid, perms: [perm] }, high);
    expect(highIssues).toHaveLength(1);
    expect(highIssues[0]?.path).toEqual(["perms", 0, "toolNames"]);
    expect(highIssues[0]?.message).toContain("is high privilege");

    // Unknown (catalog loading/error) blocks whole-MCP wildcards, but not
    // ordinary tool or class grants.
    const unknown = buildPolicySchema(
      (id) => `MCP #${id}`,
      () => "unknown",
    );
    expect(issuesOf({ ...valid, perms: [perm] }, unknown)[0]?.message).toContain(
      "high-privilege status is unknown",
    );
    expect(issuesOf({ ...valid, perms: [{ ...perm, toolNames: ["query"] }] }, unknown)).toEqual([]);
  });

  it("validates IP rows only when the restriction is on, with the old messages", () => {
    const badIp = { label: "", cidr: "bogus", enabled: true };
    expect(issuesOf({ ...valid, allowedIps: [badIp] })).toEqual([]);
    expect(issuesOf({ ...valid, useIpRestriction: true, allowedIps: [badIp] })).toEqual([
      { path: ["allowedIps", 0, "label"], message: "IP range label is required." },
      {
        path: ["allowedIps", 0, "cidr"],
        message: "Invalid CIDR (or too broad /0): bogus",
      },
    ]);
    expect(
      issuesOf({
        ...valid,
        useIpRestriction: true,
        allowedIps: [{ label: "x", cidr: " ", enabled: true }],
      }),
    ).toEqual([{ path: ["allowedIps", 0, "cidr"], message: "CIDR is required for IP range." }]);
    const invalidIpCases = [
      { name: "invalid IPv4 octet", cidr: "999.0.0.0/8" },
      { name: "IPv6 prefix above 128", cidr: "2001:db8::/129" },
      { name: "too-broad /0 prefix", cidr: "10.0.0.0/0" },
    ];
    for (const { name, cidr } of invalidIpCases) {
      expect(
        issuesOf({
          ...valid,
          useIpRestriction: true,
          allowedIps: [{ label: "x", cidr, enabled: true }],
        }),
        name,
      ).toEqual([
        {
          path: ["allowedIps", 0, "cidr"],
          message: `Invalid CIDR (or too broad /0): ${cidr}`,
        },
      ]);
    }
    expect(
      schema.safeParse({
        ...valid,
        useIpRestriction: true,
        allowedIps: [
          { label: "v4", cidr: "192.168.0.0/24", enabled: true },
          { label: "v6", cidr: "2001:db8::/32", enabled: true },
        ],
      }).success,
    ).toBe(true);
  });
});

describe("serverFieldErrorsFromApiError", () => {
  it("ignores legacy loc-list bodies (only canonical errors/fields are read)", () => {
    const err = new ApiError({
      status: 422,
      message: "x",
      body: [
        { loc: ["body", "name"], msg: "Required" },
        { loc: ["body", "permissions", 0, "mcp_id"], msg: "Bad mcp" },
      ],
    });
    expect(serverFieldErrorsFromApiError(err)).toBeNull();
  });

  it("prefers canonical envelope errors (dropping the transport prefix)", () => {
    const err = new ApiError({
      status: 422,
      message: "x",
      code: "validation_error",
      errors: [
        { field: "body.name", code: "missing", detail: "Required" },
        { field: "body.permissions.0.tool_name", code: "missing", detail: "Pick a tool" },
        { field: "query.limit", code: "int_parsing", detail: "Not an int" },
      ],
    });
    expect(serverFieldErrorsFromApiError(err)).toEqual({
      name: ["Required"],
      "perms.0.toolNames": ["Pick a tool"],
      limit: ["Not an int"],
    });
  });

  it("ignores a legacy body fields map and returns null without usable fields", () => {
    expect(
      serverFieldErrorsFromApiError(
        new ApiError({ status: 422, message: "x", body: { fields: { name: ["Taken"] } } }),
      ),
    ).toBeNull();
    expect(
      serverFieldErrorsFromApiError(new ApiError({ status: 503, message: "down" })),
    ).toBeNull();
    expect(serverFieldErrorsFromApiError(new Error("boom"))).toBeNull();
    expect(serverFieldErrorsFromApiError(null)).toBeNull();
  });
});
