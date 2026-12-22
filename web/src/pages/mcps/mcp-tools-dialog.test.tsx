import { expectNoSeriousAxeViolations } from "@jakeperalta7/ui-components/test/axe";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { McpOut, McpToolOut, McpToolsOut } from "../../api/types";
import { server } from "../../test/server";
import { McpToolsDialog } from "./mcp-tools-dialog";

const MCP = { id: 7, name: "github", status: "connected" } as unknown as McpOut;
const TOOLS_URL = "/api/admin/mcps/7/tools";

function toolFixture(overrides: Partial<McpToolOut> = {}): McpToolOut {
  return {
    name: "create_issue",
    title: "Create issue",
    description: "Create an issue in the repository.",
    tool_class: "write",
    read_only_hint: false,
    destructive_hint: false,
    idempotent_hint: false,
    open_world_hint: true,
    input_schema: null,
    input_schema_bytes: null,
    input_schema_truncated: false,
    ...overrides,
  };
}

function toolsFixture(overrides: Partial<McpToolsOut> = {}): McpToolsOut {
  return {
    mcp_id: 7,
    mcp_name: "github",
    workspace_id: 1,
    workspace_name: "Support",
    status: "connected",
    connected: true,
    reason: null,
    total: 2,
    returned: 2,
    offset: 0,
    schema_included: false,
    schema_truncated: false,
    tools: [
      toolFixture(),
      toolFixture({
        name: "delete_issue",
        title: null,
        description: "Delete an issue.",
        tool_class: "destructive",
        read_only_hint: false,
        destructive_hint: true,
        open_world_hint: false,
      }),
    ],
    ...overrides,
  };
}

function renderDialog() {
  const onClose = vi.fn();
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const utils = render(
    <QueryClientProvider client={queryClient}>
      <McpToolsDialog mcp={MCP} onClose={onClose} />
    </QueryClientProvider>,
  );
  return { ...utils, onClose };
}

beforeEach(() => {
  Object.defineProperty(navigator, "clipboard", {
    value: { writeText: vi.fn().mockResolvedValue(undefined) },
    configurable: true,
  });
});

describe("McpToolsDialog", () => {
  it("shows a loading state before the inventory resolves", () => {
    server.use(http.get(TOOLS_URL, () => HttpResponse.json(toolsFixture())));
    renderDialog();
    expect(screen.getByText("Loading tools…")).toBeInTheDocument();
  });

  it("lists tools with text class badges, hint chips and no secret fields", async () => {
    const hostile = {
      ...toolsFixture(),
      env: { API_TOKEN: "env-secret-marker" },
      headers: { Authorization: "header-secret-marker" },
      tools: [
        {
          ...toolFixture({ read_only_hint: true, tool_class: "read", open_world_hint: false }),
          output_schema: { secret: "output-secret-marker" },
          meta: { secret: "meta-secret-marker" },
        },
        toolFixture({ name: "delete_issue", tool_class: "destructive", destructive_hint: true }),
      ],
    } as unknown as McpToolsOut;
    server.use(http.get(TOOLS_URL, () => HttpResponse.json(hostile)));

    renderDialog();

    expect(await screen.findByText("create_issue")).toBeInTheDocument();
    expect(screen.getByText("delete_issue")).toBeInTheDocument();
    // Class is carried by text, never colour alone.
    expect(screen.getByText("read class")).toBeInTheDocument();
    expect(screen.getByText("destructive class")).toBeInTheDocument();
    expect(screen.getByText("read-only")).toBeInTheDocument();
    expect(screen.getByText("open-world")).toBeInTheDocument();

    const body = document.body.textContent ?? "";
    expect(body).not.toContain("env-secret-marker");
    expect(body).not.toContain("header-secret-marker");
    expect(body).not.toContain("output-secret-marker");
    expect(body).not.toContain("meta-secret-marker");
    expect(screen.queryByText(/Authorization/)).not.toBeInTheDocument();
  });

  it("explains a not-connected MCP with its honest reason", async () => {
    server.use(
      http.get(TOOLS_URL, () =>
        HttpResponse.json(
          toolsFixture({
            connected: false,
            status: "failed",
            reason: "handle not connected (status=failed: container exited)",
            total: 0,
            returned: 0,
            tools: [],
          }),
        ),
      ),
    );

    renderDialog();

    expect(await screen.findByText("This MCP is not connected.")).toBeInTheDocument();
    expect(screen.getByText(/container exited/)).toBeInTheDocument();
    expect(screen.queryByLabelText("Filter by exact tool name")).not.toBeInTheDocument();
  });

  it("shows an empty state when a connected MCP reports no tools", async () => {
    server.use(
      http.get(TOOLS_URL, () =>
        HttpResponse.json(toolsFixture({ total: 0, returned: 0, tools: [] })),
      ),
    );

    renderDialog();

    expect(await screen.findByText("No tools reported")).toBeInTheDocument();
  });

  it("sends the debounced exact-name filter and offers to clear a no-match", async () => {
    const urls: string[] = [];
    server.use(
      http.get(TOOLS_URL, ({ request }) => {
        urls.push(request.url);
        const tool = new URL(request.url).searchParams.get("tool");
        return HttpResponse.json(
          tool ? toolsFixture({ total: 0, returned: 0, tools: [] }) : toolsFixture(),
        );
      }),
    );

    renderDialog();
    await screen.findByText("create_issue");

    fireEvent.change(screen.getByLabelText("Filter by exact tool name"), {
      target: { value: "missing_tool" },
    });

    expect(await screen.findByText(/No tool named/)).toBeInTheDocument();
    expect(urls.at(-1)).toContain("tool=missing_tool");

    fireEvent.click(screen.getByRole("button", { name: "Clear filter" }));
    expect(await screen.findByText("create_issue")).toBeInTheDocument();
  });

  it("loads more pages by offset until returned reaches total", async () => {
    const urls: string[] = [];
    server.use(
      http.get(TOOLS_URL, ({ request }) => {
        urls.push(request.url);
        const offset = Number(new URL(request.url).searchParams.get("offset") ?? "0");
        return HttpResponse.json(
          offset === 0
            ? toolsFixture({
                total: 2,
                returned: 1,
                offset: 0,
                tools: [toolFixture({ name: "first_tool" })],
              })
            : toolsFixture({
                total: 2,
                returned: 1,
                offset: 1,
                tools: [toolFixture({ name: "second_tool" })],
              }),
        );
      }),
    );

    renderDialog();
    await screen.findByText("first_tool");

    fireEvent.click(screen.getByRole("button", { name: /Load more/ }));

    expect(await screen.findByText("second_tool")).toBeInTheDocument();
    expect(screen.getByText("first_tool")).toBeInTheDocument();
    expect(urls.some((url) => url.includes("offset=1"))).toBe(true);
    await waitFor(() =>
      expect(screen.queryByRole("button", { name: /Load more/ })).not.toBeInTheDocument(),
    );
  });

  it("fetches a schema only when expanded and renders it with a truncation warning", async () => {
    const urls: string[] = [];
    server.use(
      http.get(TOOLS_URL, ({ request }) => {
        const url = new URL(request.url);
        urls.push(url.toString());
        if (url.searchParams.get("include_schema") === "true") {
          return HttpResponse.json(
            toolsFixture({
              total: 1,
              returned: 1,
              schema_included: true,
              schema_truncated: true,
              tools: [
                toolFixture({
                  name: "create_issue",
                  input_schema: {
                    type: "object",
                    properties: { title: { type: "string" } },
                  },
                  input_schema_bytes: 68,
                  input_schema_truncated: true,
                }),
              ],
            }),
          );
        }
        return HttpResponse.json(toolsFixture());
      }),
    );

    renderDialog();
    await screen.findByText("create_issue");
    expect(urls.some((url) => url.includes("include_schema=true"))).toBe(false);

    fireEvent.click(screen.getByRole("button", { name: "View input schema for create_issue" }));

    const schemaGroup = await screen.findByRole("group", {
      name: "Input schema for create_issue",
    });
    expect(schemaGroup).toHaveTextContent('"title"');
    expect(screen.getByText(/Schema truncated to fit the response budget/)).toBeInTheDocument();
    expect(urls.at(-1)).toContain("include_schema=true");
    expect(urls.at(-1)).toContain("tool=create_issue");

    fireEvent.click(screen.getByRole("button", { name: "Copy input schema for create_issue" }));
    await waitFor(() =>
      expect(navigator.clipboard.writeText).toHaveBeenCalledWith(
        expect.stringContaining('"title"'),
      ),
    );
  });

  it("renders an error state with retry when the inventory fails", async () => {
    server.use(http.get(TOOLS_URL, () => new HttpResponse(null, { status: 500 })));

    renderDialog();

    expect(await screen.findByText("Could not load tools")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Try again/ })).toBeInTheDocument();
  });

  it("renders explicit false hints as explicit negatives, not as unset", async () => {
    server.use(
      http.get(TOOLS_URL, () =>
        HttpResponse.json(
          toolsFixture({
            total: 1,
            returned: 1,
            tools: [
              toolFixture({
                read_only_hint: false,
                destructive_hint: false,
                idempotent_hint: false,
                open_world_hint: false,
              }),
            ],
          }),
        ),
      ),
    );

    renderDialog();
    await screen.findByText("create_issue");

    expect(screen.getByText("not read-only")).toBeInTheDocument();
    expect(screen.getByText("not destructive")).toBeInTheDocument();
    expect(screen.getByText("not idempotent")).toBeInTheDocument();
    expect(screen.getByText("not open-world")).toBeInTheDocument();
    expect(screen.queryByText("No hint annotations.")).not.toBeInTheDocument();
  });

  it("says no hint annotations only when every hint is unset", async () => {
    server.use(
      http.get(TOOLS_URL, () =>
        HttpResponse.json(
          toolsFixture({
            total: 1,
            returned: 1,
            tools: [
              toolFixture({
                read_only_hint: null,
                destructive_hint: null,
                idempotent_hint: null,
                open_world_hint: null,
              }),
            ],
          }),
        ),
      ),
    );

    renderDialog();
    await screen.findByText("create_issue");

    expect(screen.getByText("No hint annotations.")).toBeInTheDocument();
  });

  it("has no serious axe violations with the dialog open", async () => {
    server.use(http.get(TOOLS_URL, () => HttpResponse.json(toolsFixture())));
    renderDialog();
    await screen.findByText("create_issue");
    // The dialog is portaled outside the render container.
    await expectNoSeriousAxeViolations(document.body);
  });
});
