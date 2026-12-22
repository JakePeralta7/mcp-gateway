import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "../../api/client";
import { SkillSourcesPage } from "./skill-sources-page";

const mocks = vi.hoisted(() => ({
  createMutate: vi.fn(),
  updateMutate: vi.fn(),
  deleteMutate: vi.fn(),
  syncMutate: vi.fn(),
  rotateMutate: vi.fn(),
  applyMutate: vi.fn(),
  rollbackMutate: vi.fn(),
  sourcesRefetch: vi.fn(),
  revisionsRefetch: vi.fn(),
  sourcesData: null as unknown,
  sourcesError: null as unknown,
  revisionsData: null as unknown,
  toastSuccess: vi.fn(),
  toastError: vi.fn(),
}));

vi.mock("../../api/skills", () => ({
  useSkillSources: () => ({
    data: mocks.sourcesData,
    isLoading: false,
    isError: mocks.sourcesError != null,
    error: mocks.sourcesError,
    refetch: mocks.sourcesRefetch,
  }),
  useSkillSource: () => ({ data: null }),
  useSkillSourceRevisions: () => ({
    data: mocks.revisionsData,
    isLoading: false,
    error: null,
    refetch: mocks.revisionsRefetch,
  }),
  useCreateSkillSource: () => ({ mutateAsync: mocks.createMutate, isPending: false }),
  useUpdateSkillSource: () => ({ mutateAsync: mocks.updateMutate, isPending: false }),
  useDeleteSkillSource: () => ({ mutateAsync: mocks.deleteMutate, isPending: false }),
  useSyncSkillSource: () => ({
    mutateAsync: mocks.syncMutate,
    isPending: false,
    variables: undefined,
  }),
  useRotateSkillSourceCredential: () => ({ mutateAsync: mocks.rotateMutate, isPending: false }),
  useApplySkillSourceRevision: () => ({
    mutateAsync: mocks.applyMutate,
    isPending: false,
    variables: undefined,
  }),
  useRollbackSkillSource: () => ({
    mutateAsync: mocks.rollbackMutate,
    isPending: false,
    variables: undefined,
  }),
}));

vi.mock("../../api/hooks", () => ({
  useWorkspaces: () => ({ data: [{ id: 1, name: "Alpha" }] }),
}));

vi.mock("../../contexts/workspace-context", () => ({
  useWorkspace: () => ({ workspace: { id: 1, name: "Alpha" } }),
}));

vi.mock("sonner", () => ({
  toast: { success: mocks.toastSuccess, error: mocks.toastError },
}));

function source(overrides: Record<string, unknown> = {}) {
  return {
    id: 7,
    workspace_id: 1,
    is_global: false,
    label: "hub-skills",
    repo_url: "https://github.com/acme/skills.git",
    ref: "main",
    source_mode: "track",
    subdir: "skills",
    credential_hint: "g***************4",
    schedule_seconds: 3600,
    auto_apply: false,
    enabled: true,
    next_sync_at: "2026-12-20T10:00:00Z",
    last_attempt_at: null,
    last_synced_at: "2026-12-19T10:00:00Z",
    last_commit: "a".repeat(40),
    last_good_commit: "a".repeat(40),
    last_status: "staged",
    last_error: null,
    failure_count: 0,
    updated_at: null,
    updated_by: null,
    ...overrides,
  };
}

function revision(overrides: Record<string, unknown> = {}) {
  return {
    id: 3,
    source_id: 7,
    commit_sha: "b".repeat(40),
    state: "staged",
    manifest: [
      {
        name: "ecosystem-map",
        version: "version-1",
        path: "skills/ecosystem-map",
        files: [
          { path: "SKILL.md", digest: "d", size: 100 },
          { path: "references/a.md", digest: "e", size: 50 },
        ],
      },
    ],
    diff: { added: ["new-skill"], updated: ["ecosystem-map"], removed: [] },
    error: null,
    applied_at: null,
    created_at: "2026-12-20T09:00:00Z",
    created_by: "admin",
    ...overrides,
  };
}

/** The list renders a desktop table and mobile cards, so row controls appear twice. */
function firstButton(name: string | RegExp): HTMLElement {
  return screen.getAllByRole("button", { name })[0] as HTMLElement;
}

function firstText(text: string): HTMLElement {
  return screen.getAllByText(text)[0] as HTMLElement;
}

afterEach(() => {
  // Radix leaves pointer-events: none on <body> when a modal unmounts mid-test.
  document.body.style.pointerEvents = "";
});

beforeEach(() => {
  vi.clearAllMocks();
  mocks.sourcesData = { sources: [source()] };
  mocks.sourcesError = null;
  mocks.revisionsData = { revisions: [revision()] };
  mocks.sourcesRefetch.mockResolvedValue(undefined);
  mocks.revisionsRefetch.mockResolvedValue(undefined);
});

describe("SkillSourcesPage", () => {
  it("names the page Skill sources under a Skills breadcrumb", () => {
    render(<SkillSourcesPage />);

    expect(screen.getByRole("heading", { level: 1, name: "Skill sources" })).toBeInTheDocument();
    const breadcrumb = screen.getByRole("navigation", { name: "Breadcrumb" });
    expect(within(breadcrumb).getByRole("link", { name: "Skills" })).toHaveAttribute(
      "href",
      "/skills",
    );
    expect(within(breadcrumb).getByText("Skill sources")).toBeInTheDocument();
  });

  it("filters sources with the table search and clears back to the full list", () => {
    mocks.sourcesData = {
      sources: [
        source(),
        source({ id: 8, label: "other-skills", repo_url: "https://github.com/acme/other.git" }),
      ],
    };
    render(<SkillSourcesPage />);

    const search = screen.getByRole("searchbox", { name: "Search skill sources" });
    fireEvent.change(search, { target: { value: "hub-skills" } });

    expect(screen.getAllByText("hub-skills").length).toBeGreaterThan(0);
    expect(screen.queryAllByText("other-skills")).toHaveLength(0);

    fireEvent.change(search, { target: { value: "no-such-source" } });
    expect(screen.getByText("No results match your filters")).toBeInTheDocument();

    fireEvent.click(screen.getAllByRole("button", { name: "Clear filters" })[0] as HTMLElement);
    expect(screen.getAllByText("other-skills").length).toBeGreaterThan(0);
  });

  it("matches the displayed repository URL and disabled label", () => {
    mocks.sourcesData = {
      sources: [
        source(),
        source({ id: 8, label: "other-skills", repo_url: "https://github.com/acme/other.git" }),
        source({
          id: 9,
          label: "off-skills",
          repo_url: "https://github.com/acme/off.git",
          enabled: false,
        }),
      ],
    };
    render(<SkillSourcesPage />);

    const search = screen.getByRole("searchbox", { name: "Search skill sources" });
    fireEvent.change(search, { target: { value: "acme/other" } });
    expect(screen.getAllByText("other-skills").length).toBeGreaterThan(0);
    expect(screen.queryAllByText("hub-skills")).toHaveLength(0);

    fireEvent.change(search, { target: { value: "disabled" } });
    expect(screen.getAllByText("off-skills").length).toBeGreaterThan(0);
    expect(screen.queryAllByText("other-skills")).toHaveLength(0);
  });

  it("lists scope, status, next sync, last error and the credential hint", () => {
    mocks.sourcesData = {
      sources: [
        source({
          last_status: "failed",
          last_error: "auth_failed: repository rejected the token",
          credential_hint: "g***************4",
        }),
      ],
    };
    render(<SkillSourcesPage />);

    expect(firstText("hub-skills")).toBeInTheDocument();
    expect(firstText("https://github.com/acme/skills.git")).toBeInTheDocument();
    expect(firstText("Workspace")).toBeInTheDocument();
    expect(firstText("Alpha")).toBeInTheDocument();
    expect(screen.getAllByText("failed").length).toBeGreaterThan(0);
    expect(firstText("auth_failed: repository rejected the token")).toBeInTheDocument();
    expect(firstText("g***************4")).toBeInTheDocument();
    expect(screen.getByRole("columnheader", { name: /Last error/ })).toBeInTheDocument();
  });

  it("creates a source from the form with a write-only credential", async () => {
    mocks.createMutate.mockResolvedValue(source());
    render(<SkillSourcesPage />);

    fireEvent.click(screen.getByRole("button", { name: /New git source/ }));
    fireEvent.change(screen.getByLabelText("Label"), { target: { value: "hub" } });
    fireEvent.change(screen.getByLabelText("Repository URL"), {
      target: { value: "https://github.com/acme/skills.git" },
    });
    fireEvent.change(screen.getByLabelText("Access token"), {
      target: { value: "super-secret-token" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Create source" }));

    await waitFor(() => expect(mocks.createMutate).toHaveBeenCalledTimes(1));
    expect(mocks.createMutate).toHaveBeenCalledWith({
      workspace_id: 1,
      is_global: false,
      label: "hub",
      repo_url: "https://github.com/acme/skills.git",
      ref: "main",
      source_mode: "track",
      subdir: "",
      credential: "super-secret-token",
      schedule_seconds: null,
      auto_apply: false,
      enabled: true,
    });
    await waitFor(() => expect(mocks.toastSuccess).toHaveBeenCalledWith("Source created"));
  });

  it("rejects a non-HTTPS repository URL before calling the API", async () => {
    render(<SkillSourcesPage />);

    fireEvent.click(screen.getByRole("button", { name: /New git source/ }));
    fireEvent.change(screen.getByLabelText("Label"), { target: { value: "hub" } });
    fireEvent.change(screen.getByLabelText("Repository URL"), {
      target: { value: "http://github.com/acme/skills.git" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Create source" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("must use HTTPS");
    expect(mocks.createMutate).not.toHaveBeenCalled();
  });

  it("edits a source without resending a blank credential", async () => {
    const user = userEvent.setup({ pointerEventsCheck: 0 });
    mocks.updateMutate.mockResolvedValue(source({ label: "renamed" }));
    render(<SkillSourcesPage />);

    await user.click(firstButton("Actions for hub-skills"));
    fireEvent.click(await screen.findByRole("menuitem", { name: /Edit source/ }));
    fireEvent.change(screen.getByLabelText("Label"), { target: { value: "renamed" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));

    await waitFor(() => expect(mocks.updateMutate).toHaveBeenCalledTimes(1));
    const [{ id, body }] = mocks.updateMutate.mock.calls[0] as [
      { id: number; body: Record<string, unknown> },
    ];
    expect(id).toBe(7);
    expect(body.label).toBe("renamed");
    expect(body).not.toHaveProperty("credential");
    expect(body).not.toHaveProperty("workspace_id");
    expect(body).not.toHaveProperty("is_global");
  });

  it("syncs a source and reports a staged outcome", async () => {
    mocks.syncMutate.mockResolvedValue({
      source_id: 7,
      status: "staged",
      commit: "c".repeat(40),
      revision_id: 4,
      diff: { added: ["one"], updated: [], removed: [] },
    });
    render(<SkillSourcesPage />);

    fireEvent.click(firstButton("Sync hub-skills"));

    await waitFor(() => expect(mocks.syncMutate).toHaveBeenCalledWith({ id: 7, apply: undefined }));
    await waitFor(() =>
      expect(mocks.toastSuccess).toHaveBeenCalledWith(
        "Sync staged for review",
        expect.objectContaining({ description: expect.stringContaining("History") }),
      ),
    );
    expect(mocks.sourcesRefetch).toHaveBeenCalled();
  });

  it("surfaces a sync conflict as an error toast and refreshes the list", async () => {
    mocks.syncMutate.mockRejectedValue(
      new ApiError({ status: 409, message: "a sync is already running for this source" }),
    );
    render(<SkillSourcesPage />);

    fireEvent.click(firstButton("Sync hub-skills"));

    await waitFor(() => expect(mocks.toastError).toHaveBeenCalled());
    const [, options] = mocks.toastError.mock.calls[0] as [string, { description: string }];
    expect(options.description).toContain("already running");
    expect(mocks.sourcesRefetch).toHaveBeenCalled();
  });

  it("applies a staged revision after an inline confirmation", async () => {
    mocks.applyMutate.mockResolvedValue({
      source_id: 7,
      status: "applied",
      diff: { added: ["new-skill"], updated: [], removed: [] },
    });
    render(<SkillSourcesPage />);

    fireEvent.click(firstButton("History for hub-skills"));
    expect(await screen.findByText("Manifest")).toBeInTheDocument();
    expect(screen.getByText(/1 skill/)).toBeInTheDocument();
    expect(screen.getAllByText(/2 files/).length).toBeGreaterThan(0);

    fireEvent.click(screen.getByRole("button", { name: "Apply staged revision" }));
    expect(mocks.applyMutate).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Apply revision" }));

    await waitFor(() => expect(mocks.applyMutate).toHaveBeenCalledWith({ id: 7, revisionId: 3 }));
    await waitFor(() => expect(mocks.revisionsRefetch).toHaveBeenCalled());
  });

  it("requires confirmation before rolling back an applied revision", async () => {
    mocks.revisionsData = {
      revisions: [revision({ state: "applied", applied_at: "2026-12-20T09:30:00Z" })],
    };
    mocks.rollbackMutate.mockResolvedValue({ source_id: 7, status: "applied" });
    render(<SkillSourcesPage />);

    fireEvent.click(firstButton("History for hub-skills"));
    fireEvent.click(await screen.findByRole("button", { name: "Roll back to this revision" }));
    expect(mocks.rollbackMutate).not.toHaveBeenCalled();
    expect(screen.getByRole("alertdialog")).toHaveTextContent("replaced");
    fireEvent.click(screen.getByRole("button", { name: "Roll back" }));

    await waitFor(() =>
      expect(mocks.rollbackMutate).toHaveBeenCalledWith({ id: 7, revisionId: 3 }),
    );
  });

  it("renders a failed revision's sanitized error without apply or rollback", async () => {
    mocks.revisionsData = {
      revisions: [
        revision({
          state: "failed",
          error: "auth_failed: repository rejected the token",
          manifest: [],
          diff: {},
        }),
      ],
    };
    render(<SkillSourcesPage />);

    fireEvent.click(firstButton("History for hub-skills"));

    expect(
      await screen.findByText("auth_failed: repository rejected the token"),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Apply staged revision" })).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Roll back to this revision" }),
    ).not.toBeInTheDocument();
  });

  it("rotates a credential through the write-only dialog", async () => {
    const user = userEvent.setup({ pointerEventsCheck: 0 });
    mocks.rotateMutate.mockResolvedValue(source({ credential_hint: "n************t" }));
    render(<SkillSourcesPage />);

    await user.click(firstButton("Actions for hub-skills"));
    fireEvent.click(await screen.findByRole("menuitem", { name: /Rotate credential/ }));
    fireEvent.change(screen.getByLabelText("New access token"), {
      target: { value: "brand-new-token" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Rotate credential" }));

    await waitFor(() =>
      expect(mocks.rotateMutate).toHaveBeenCalledWith({ id: 7, credential: "brand-new-token" }),
    );
    await waitFor(() =>
      expect(mocks.toastSuccess).toHaveBeenCalledWith("Credential rotated", expect.anything()),
    );
    expect(screen.queryByDisplayValue("brand-new-token")).not.toBeInTheDocument();
  });

  it("deletes a source only after confirmation", async () => {
    const user = userEvent.setup({ pointerEventsCheck: 0 });
    mocks.deleteMutate.mockResolvedValue(undefined);
    render(<SkillSourcesPage />);

    await user.click(firstButton("Actions for hub-skills"));
    fireEvent.click(await screen.findByRole("menuitem", { name: /Delete source/ }));
    expect(mocks.deleteMutate).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Delete source" }));

    await waitFor(() => expect(mocks.deleteMutate).toHaveBeenCalledWith({ id: 7 }));
  });

  it("shows a load error with a retry action", () => {
    mocks.sourcesError = new Error("network down");
    render(<SkillSourcesPage />);

    expect(screen.getByText("Could not load skill sources")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /Try again/ }));
    expect(mocks.sourcesRefetch).toHaveBeenCalled();
  });
});
