import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { SkillsPage } from "./skills-page";

const mocks = vi.hoisted(() => ({
  catalog: null as unknown,
  refetch: vi.fn(),
}));

vi.mock("../../api/skills", () => ({
  useSkillCatalog: () => mocks.catalog,
  useCreateSkillCatalogEntry: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useUpdateSkillCatalogEntry: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useDeleteSkillCatalogEntry: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useRotateSkillCatalogToken: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useReloadSkillCatalog: () => ({ mutateAsync: vi.fn(), isPending: false }),
}));

vi.mock("../../api/hooks", () => ({
  useWorkspaces: () => ({ data: [{ id: 1, name: "Alpha" }] }),
}));

vi.mock("../../contexts/workspace-context", () => ({
  useWorkspace: () => ({ workspace: { id: 1, name: "Alpha" } }),
}));

function entry(overrides: Record<string, unknown> = {}) {
  return {
    id: 1,
    workspace_id: 1,
    is_global: false,
    name: "alpha-skill",
    description: "First skill",
    version: "v1",
    enabled: true,
    manifest: "# Alpha",
    files: [],
    ...overrides,
  };
}

beforeEach(() => {
  mocks.catalog = {
    data: {
      revision: 3,
      catalogs: [],
      entries: [
        entry(),
        entry({ id: 2, name: "beta-skill", description: "Second skill" }),
        entry({ id: 3, name: "gamma-skill", description: "Third skill", enabled: false }),
      ],
    },
    isLoading: false,
    isError: false,
    error: null,
    refetch: mocks.refetch,
  };
});

describe("SkillsPage", () => {
  it("filters skills with the table search and clears back to the full list", () => {
    render(<SkillsPage />);

    const search = screen.getByRole("searchbox", { name: "Search skills" });
    fireEvent.change(search, { target: { value: "beta" } });

    expect(screen.getAllByText("beta-skill").length).toBeGreaterThan(0);
    expect(screen.queryAllByText("alpha-skill")).toHaveLength(0);

    fireEvent.change(search, { target: { value: "no-such-skill" } });
    expect(screen.getByText("No results match your filters")).toBeInTheDocument();

    fireEvent.click(screen.getAllByRole("button", { name: "Clear filters" })[0] as HTMLElement);
    expect(screen.getAllByText("alpha-skill").length).toBeGreaterThan(0);
  });

  it("matches displayed descriptions and enabled/disabled status labels", () => {
    render(<SkillsPage />);

    const search = screen.getByRole("searchbox", { name: "Search skills" });
    fireEvent.change(search, { target: { value: "Second skill" } });
    expect(screen.getAllByText("beta-skill").length).toBeGreaterThan(0);
    expect(screen.queryAllByText("alpha-skill")).toHaveLength(0);

    fireEvent.change(search, { target: { value: "disabled" } });
    expect(screen.getAllByText("gamma-skill").length).toBeGreaterThan(0);
    expect(screen.queryAllByText("beta-skill")).toHaveLength(0);
  });
});
