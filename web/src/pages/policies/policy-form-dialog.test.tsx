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
  mcpsData: [
    { id: 5, name: "filesystem", tools: ["read_file", "write_file"] },
    { id: 6, name: "database", tools: ["query"] },
  ],
  agentsData: [{ id: 3, name: "agent-1", enabled: true }],
}));

vi.mock("../../contexts/workspace-context", () => ({
  useWorkspace: () => ({ workspace: { id: 1, name: "WS" } }),
}));

vi.mock("../../api/hooks", () => ({
  useMcps: () => ({
    data: mocks.mcpsData,
    isLoading: false,
    isError: false,
    error: null,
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
    // field error is gone. (Choosing tools goes through ToolMultiSelect's
    // Radix popover, which this fireEvent harness cannot drive in jsdom;
    // that component is untouched by the pilot.)
    fireEvent.click(screen.getByRole("button", { name: "Remove" }));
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

  it("maps a FastAPI 422 field error onto the field with focus, then clears on successful retry", async () => {
    mocks.createMutate.mockRejectedValueOnce(
      new ApiError({
        status: 422,
        message: "detail-json",
        body: [{ loc: ["body", "name"], msg: "Name already taken." }],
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
});

describe("buildPolicySchema (rule parity with validateDraft)", () => {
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

  function issuesOf(value: unknown): { path: (string | number)[]; message: string }[] {
    const result = schema.safeParse(value);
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
    expect(
      schema.safeParse({
        ...valid,
        useIpRestriction: true,
        allowedIps: [{ label: "v6", cidr: "2001:db8::/32", enabled: true }],
      }).success,
    ).toBe(true);
  });
});

describe("serverFieldErrorsFromApiError", () => {
  it("translates FastAPI loc paths (dropping body, mapping snake_case)", () => {
    const err = new ApiError({
      status: 422,
      message: "x",
      body: [
        { loc: ["body", "name"], msg: "Required" },
        { loc: ["body", "permissions", 0, "mcp_id"], msg: "Bad mcp" },
        { loc: ["body", "allowed_ips", 1, "cidr"], msg: "Bad cidr" },
        { loc: ["body", "hitl_webhook_url"], msg: "Bad url" },
      ],
    });
    expect(serverFieldErrorsFromApiError(err)).toEqual({
      name: ["Required"],
      "perms.0.mcpId": ["Bad mcp"],
      "allowedIps.1.cidr": ["Bad cidr"],
      hitlWebhookUrl: ["Bad url"],
    });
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

  it("accepts a fields record and returns null without usable fields", () => {
    expect(
      serverFieldErrorsFromApiError(
        new ApiError({ status: 422, message: "x", body: { fields: { name: ["Taken"] } } }),
      ),
    ).toEqual({ name: ["Taken"] });
    expect(
      serverFieldErrorsFromApiError(new ApiError({ status: 503, message: "down" })),
    ).toBeNull();
    expect(serverFieldErrorsFromApiError(new Error("boom"))).toBeNull();
    expect(serverFieldErrorsFromApiError(null)).toBeNull();
  });
});
