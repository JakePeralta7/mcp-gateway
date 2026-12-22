import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { AdminCatalogEntryOut, McpCatalogEntryOut } from "../../api/types";
import { CatalogBrowser } from "./catalog-browser";

const HASH = "a".repeat(64);

function catalogEntry(overrides: Partial<McpCatalogEntryOut> = {}): McpCatalogEntryOut {
  return {
    key: "alpha",
    name: "Alpha",
    description: "Reads files from disk",
    image: "example/alpha:1.0.0",
    command: [],
    env: [
      { name: "TOKEN", description: "", required: true, default: null, secret: true },
      { name: "MODE", description: "", required: false, default: "do-not-render", secret: false },
    ],
    persistent: true,
    data_path: "/data",
    tool_annotations: {},
    transport: "stdio",
    container_port: null,
    path: "/mcp",
    publish: true,
    network: null,
    disable_network: false,
    headers: {},
    high_privilege: true,
    ...overrides,
  };
}

function adminEntry(overrides: Partial<AdminCatalogEntryOut> = {}): AdminCatalogEntryOut {
  const base = catalogEntry();
  return {
    ...base,
    command: base.command ?? [],
    env: base.env ?? [],
    persistent: base.persistent ?? false,
    tool_annotations: base.tool_annotations ?? {},
    transport: base.transport ?? "stdio",
    path: base.path ?? "/mcp",
    publish: base.publish ?? true,
    headers: base.headers ?? {},
    source: "builtin",
    seed_hash: HASH,
    drifted: false,
    revision: 4,
    updated_at: "2026-01-02T03:04:05Z",
    updated_by: "admin",
    ...overrides,
  };
}

describe("CatalogBrowser", () => {
  it("shows configured, privilege, tier, transport, env and source metadata", () => {
    render(
      <CatalogBrowser
        entries={[
          catalogEntry(),
          adminEntry({
            key: "beta",
            name: "Beta",
            description: "HTTP service",
            transport: "http",
            container_port: 8080,
            network: null,
            drifted: true,
            high_privilege: false,
            env: [],
            persistent: false,
          }),
        ]}
        loading={false}
        configuredKeys={new Set(["beta"])}
      />,
    );

    expect(screen.getByText("Configured in workspace")).toBeInTheDocument();
    expect(screen.getByText("High privilege")).toBeInTheDocument();
    expect(screen.getByText(/whole-MCP wildcard policy grants are rejected/i)).toBeInTheDocument();
    expect(screen.getAllByText("No network").length).toBeGreaterThan(0);
    expect(screen.getByText("HTTP :8080")).toBeInTheDocument();
    expect(screen.getByText("2 env vars")).toBeInTheDocument();
    expect(screen.getByText("persistent")).toBeInTheDocument();
    expect(screen.getByText("Builtin")).toBeInTheDocument();
    expect(screen.getByText("Drifted")).toBeInTheDocument();
    expect(screen.getByText(/seed aaaaaaaa/)).toHaveAttribute("title", HASH);
  });

  it("never renders env default values", () => {
    render(<CatalogBrowser entries={[catalogEntry()]} loading={false} />);
    expect(screen.queryByText("do-not-render")).not.toBeInTheDocument();
  });

  it("filters by name, key and description", () => {
    render(
      <CatalogBrowser
        entries={[
          catalogEntry(),
          catalogEntry({ key: "beta", name: "Beta", description: "Talks over HTTP" }),
        ]}
        loading={false}
      />,
    );
    const search = screen.getByLabelText("Search catalog");

    fireEvent.change(search, { target: { value: "beta" } });
    expect(screen.getByRole("heading", { name: "Beta" })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Alpha" })).not.toBeInTheDocument();

    fireEvent.change(search, { target: { value: "files" } });
    expect(screen.getByRole("heading", { name: "Alpha" })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Beta" })).not.toBeInTheDocument();
  });

  it("shows a clear-search empty state when nothing matches", () => {
    render(<CatalogBrowser entries={[catalogEntry()]} loading={false} />);
    fireEvent.change(screen.getByLabelText("Search catalog"), {
      target: { value: "no-such-entry" },
    });
    expect(screen.getByText("No matching MCPs")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Clear search" }));
    expect(screen.getByRole("heading", { name: "Alpha" })).toBeInTheDocument();
  });

  it("uses role-aware copy for an empty catalog", () => {
    const { rerender } = render(<CatalogBrowser entries={[]} loading={false} />);
    expect(screen.getByText("No MCPs available")).toBeInTheDocument();
    expect(screen.getByText(/available to this workspace yet/i)).toBeInTheDocument();

    const onCreateEntry = vi.fn();
    rerender(
      <CatalogBrowser
        entries={[]}
        loading={false}
        canManageEntries
        onCreateEntry={onCreateEntry}
      />,
    );
    expect(screen.getByText(/Create one to make an MCP available/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "New catalog entry" }));
    expect(onCreateEntry).toHaveBeenCalledTimes(1);
  });

  it("keeps the read-only member view free of add and manage actions", () => {
    render(<CatalogBrowser entries={[catalogEntry()]} loading={false} />);
    expect(screen.queryByRole("button", { name: "Add MCP" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Edit" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Delete" })).not.toBeInTheDocument();
  });
});
