import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "../../api/client";
import type { AdminCatalogEntryOut } from "../../api/types";
import { CatalogEntryDialog } from "./catalog-entry-dialog";

// Radix Switch/use-size measures with ResizeObserver, absent in jsdom.
class ResizeObserverStub {
  observe() {}
  unobserve() {}
  disconnect() {}
}
globalThis.ResizeObserver = ResizeObserverStub as unknown as typeof ResizeObserver;

const mocks = vi.hoisted(() => ({
  create: vi.fn(),
  update: vi.fn(),
  toastSuccess: vi.fn(),
}));

vi.mock("../../api/hooks", () => ({
  useConfig: () => ({
    data: {
      entries: [
        {
          key: "mcp_gateway_network",
          value: "mcp-gateway-net",
          effective_value: "mcp-gateway-net",
        },
      ],
    },
  }),
  useCreateCatalogEntry: () => ({ mutateAsync: mocks.create, isPending: false }),
  useUpdateCatalogEntry: () => ({ mutateAsync: mocks.update, isPending: false }),
}));

vi.mock("sonner", () => ({
  toast: { success: mocks.toastSuccess, error: vi.fn() },
}));

function entry(overrides: Partial<AdminCatalogEntryOut> = {}): AdminCatalogEntryOut {
  return {
    key: "alpha",
    name: "Alpha",
    description: "Alpha MCP",
    image: "example/alpha:1.0.0",
    command: [],
    env: [],
    persistent: false,
    data_path: null,
    tool_annotations: {},
    transport: "stdio",
    container_port: null,
    path: "/mcp",
    publish: true,
    network: null,
    disable_network: false,
    headers: {},
    high_privilege: false,
    source: "custom",
    seed_hash: null,
    drifted: false,
    revision: 3,
    updated_at: null,
    updated_by: "admin",
    ...overrides,
  };
}

function renderDialog(props: { entry?: AdminCatalogEntryOut; revision?: number } = {}) {
  const onOpenChange = vi.fn();
  const onReload = vi.fn();
  const view = render(
    <CatalogEntryDialog
      open
      onOpenChange={onOpenChange}
      entry={props.entry}
      revision={props.revision ?? 7}
      onReload={onReload}
    />,
  );
  return { ...view, onOpenChange, onReload };
}

function fillRequired(values: { key?: string; name?: string; image?: string } = {}) {
  fireEvent.change(screen.getByLabelText("Key"), {
    target: { value: values.key ?? "alpha" },
  });
  fireEvent.change(screen.getByLabelText("Display name"), {
    target: { value: values.name ?? "Alpha" },
  });
  fireEvent.change(screen.getByLabelText("Image"), {
    target: { value: values.image ?? "example/alpha:1.0.0" },
  });
}

beforeEach(() => {
  vi.clearAllMocks();
  mocks.create.mockReset();
  mocks.update.mockReset();
  mocks.create.mockResolvedValue({ revision: 8, key: "alpha" });
  mocks.update.mockResolvedValue({ revision: 8, key: "alpha" });
});

describe("CatalogEntryDialog", () => {
  it("validates the key before calling the create mutation", async () => {
    renderDialog();
    fillRequired({ key: "Bad Key" });
    fireEvent.click(screen.getByRole("button", { name: "Create entry" }));

    expect(await screen.findByText(/Key must be 2-100 lowercase/)).toBeInTheDocument();
    expect(mocks.create).not.toHaveBeenCalled();
  });

  it("requires a container port for HTTP transport", async () => {
    renderDialog();
    fillRequired();
    fireEvent.change(screen.getByLabelText("Transport"), { target: { value: "http" } });
    fireEvent.click(screen.getByRole("button", { name: "Create entry" }));

    expect(
      await screen.findByText("Container port is required for HTTP transport."),
    ).toBeInTheDocument();
    expect(mocks.create).not.toHaveBeenCalled();
  });

  it("creates an entry with the loaded catalog revision", async () => {
    const { onOpenChange } = renderDialog();
    fillRequired();
    fireEvent.click(screen.getByRole("button", { name: "Add env var" }));
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "TOKEN" } });
    fireEvent.change(screen.getByLabelText("Default"), { target: { value: "abc" } });
    fireEvent.click(screen.getByLabelText("Secret"));

    // A secret can never carry a default: toggling secret clears and locks it.
    const defaultInput = screen.getByLabelText("Default") as HTMLInputElement;
    expect(defaultInput).toBeDisabled();
    expect(defaultInput).toHaveValue("");

    fireEvent.click(screen.getByRole("button", { name: "Create entry" }));
    await waitFor(() => expect(mocks.create).toHaveBeenCalledTimes(1));
    expect(mocks.create).toHaveBeenCalledWith({
      entry: expect.objectContaining({
        key: "alpha",
        name: "Alpha",
        image: "example/alpha:1.0.0",
        transport: "stdio",
        path: "/mcp",
        env: [expect.objectContaining({ name: "TOKEN", secret: true, default: null })],
      }),
      expectedRevision: 7,
    });
    expect(onOpenChange).toHaveBeenCalledWith(false);
    expect(mocks.toastSuccess).toHaveBeenCalledWith("Catalog entry created");
  });

  it("edits an entry with an immutable key and the loaded revision", async () => {
    renderDialog({ entry: entry() });
    const key = screen.getByLabelText("Key") as HTMLInputElement;
    expect(key).toBeDisabled();
    expect(key).toHaveValue("alpha");

    fireEvent.change(screen.getByLabelText("Display name"), {
      target: { value: "Renamed" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));

    await waitFor(() => expect(mocks.update).toHaveBeenCalledTimes(1));
    expect(mocks.update).toHaveBeenCalledWith({
      key: "alpha",
      entry: expect.objectContaining({ key: "alpha", name: "Renamed" }),
      expectedRevision: 7,
    });
  });

  it("shows a conflict panel that keeps the form values and offers a reload", async () => {
    mocks.create.mockRejectedValue(
      new ApiError({
        status: 409,
        message: "catalog changed concurrently (expected 7, current 8)",
      }),
    );
    const { onReload } = renderDialog();
    fillRequired({ name: "Keep me" });
    fireEvent.click(screen.getByRole("button", { name: "Create entry" }));

    expect(await screen.findByText(/Catalog changed while you were editing/)).toBeInTheDocument();
    expect(screen.getByLabelText("Display name")).toHaveValue("Keep me");

    fireEvent.click(screen.getByRole("button", { name: "Reload catalog" }));
    expect(onReload).toHaveBeenCalledTimes(1);
    expect(screen.getByLabelText("Display name")).toHaveValue("Keep me");
  });

  it("masks header values until explicitly revealed", () => {
    renderDialog({
      entry: entry({ headers: { Authorization: "Bearer super-secret" } }),
    });
    const value = screen.getByLabelText("Header 1 value") as HTMLInputElement;
    expect(value).toHaveAttribute("type", "password");
    expect(value).toHaveAttribute("autocomplete", "new-password");
    expect(value).toHaveValue("Bearer super-secret");
    // The credential is never rendered as visible text.
    expect(screen.queryByText("Bearer super-secret")).not.toBeInTheDocument();

    const toggle = screen.getByRole("button", { name: "Show values" });
    expect(toggle).toHaveAttribute("aria-pressed", "false");
    fireEvent.click(toggle);
    expect(screen.getByLabelText("Header 1 value")).toHaveAttribute("type", "text");
    expect(screen.getByRole("button", { name: "Hide values" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  });

  it("offers the configured gateway tier and creates a stdio entry on it", async () => {
    renderDialog();
    fillRequired();
    const select = screen.getByLabelText("Network tier") as HTMLSelectElement;
    expect(Array.from(select.options).map((option) => option.value)).toEqual([
      "",
      "none",
      "mcp-gateway-net",
      "egress",
      "proxied",
    ]);
    fireEvent.change(select, { target: { value: "mcp-gateway-net" } });
    fireEvent.click(screen.getByRole("button", { name: "Create entry" }));

    await waitFor(() => expect(mocks.create).toHaveBeenCalledTimes(1));
    expect(mocks.create).toHaveBeenCalledWith({
      entry: expect.objectContaining({ transport: "stdio", network: "mcp-gateway-net" }),
      expectedRevision: 7,
    });
  });

  it("round-trips the gateway tier when editing", async () => {
    renderDialog({ entry: entry({ network: "mcp-gateway-net" }) });
    expect(screen.getByLabelText("Network tier")).toHaveValue("mcp-gateway-net");

    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(mocks.update).toHaveBeenCalledTimes(1));
    expect(mocks.update).toHaveBeenCalledWith(
      expect.objectContaining({
        entry: expect.objectContaining({ network: "mcp-gateway-net" }),
      }),
    );
  });

  it("shows a duplicate-key 409 as a key error, not a revision conflict", async () => {
    mocks.create.mockRejectedValue(
      new ApiError({ status: 409, message: "catalog entry already exists" }),
    );
    renderDialog();
    fillRequired();
    fireEvent.click(screen.getByRole("button", { name: "Create entry" }));

    expect(await screen.findByText("catalog entry already exists")).toBeInTheDocument();
    expect(
      screen.getByText("This key already exists. Edit the existing entry or choose another key."),
    ).toBeInTheDocument();
    expect(screen.queryByText(/Catalog changed while you were editing/)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Reload catalog" })).not.toBeInTheDocument();
  });

  it("clears a field error as soon as the field is edited", async () => {
    renderDialog();
    fillRequired({ key: "Bad Key" });
    fireEvent.click(screen.getByRole("button", { name: "Create entry" }));
    expect(await screen.findByText(/Key must be 2-100 lowercase/)).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("Key"), { target: { value: "good-key" } });
    expect(screen.queryByText(/Key must be 2-100 lowercase/)).not.toBeInTheDocument();
  });

  it("adds env rows with the backend required default", () => {
    renderDialog();
    fireEvent.click(screen.getByRole("button", { name: "Add env var" }));
    expect(screen.getByLabelText("Required")).toBeChecked();
  });

  it("keeps edits when the catalog refetches the same entry", () => {
    const view = renderDialog({ entry: entry() });
    fireEvent.change(screen.getByLabelText("Display name"), { target: { value: "Edited" } });

    view.rerender(
      <CatalogEntryDialog
        open
        onOpenChange={view.onOpenChange}
        entry={entry({ description: "Refetched" })}
        revision={7}
        onReload={view.onReload}
      />,
    );

    expect(screen.getByLabelText("Display name")).toHaveValue("Edited");
  });

  it("re-masks header values when the dialog reopens", () => {
    const props = {
      entry: entry({ headers: { Authorization: "Bearer super-secret" } }),
      revision: 7,
      onOpenChange: vi.fn(),
      onReload: vi.fn(),
    };
    const view = render(<CatalogEntryDialog open {...props} />);
    fireEvent.click(screen.getByRole("button", { name: "Show values" }));
    expect(screen.getByLabelText("Header 1 value")).toHaveAttribute("type", "text");

    view.rerender(<CatalogEntryDialog open={false} {...props} />);
    view.rerender(<CatalogEntryDialog open {...props} />);
    expect(screen.getByLabelText("Header 1 value")).toHaveAttribute("type", "password");
  });

  it("reports malformed tool-annotation JSON", async () => {
    renderDialog();
    fillRequired();
    fireEvent.change(screen.getByLabelText("Tool annotations"), {
      target: { value: "{not json" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Create entry" }));

    expect(await screen.findByText("Tool annotations must be valid JSON.")).toBeInTheDocument();
    expect(mocks.create).not.toHaveBeenCalled();
  });
});
