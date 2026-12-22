import { readFileSync } from "node:fs";
import { join } from "node:path";
import { expectNoSeriousAxeViolations } from "@jakeperalta7/ui-components/test/axe";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { AddMemberForm } from "./add-member-form";

type WorkspaceRole = "owner" | "admin" | "member";

const members = [
  { id: 1, label: "alice" },
  { id: 2, label: "bob" },
];

function renderForm({
  onSubmit = vi.fn().mockResolvedValue(true),
  roles = [{ value: "member" as const }, { value: "admin" as const }],
}: {
  onSubmit?: (values: { memberId: number; role: WorkspaceRole }) => Promise<boolean>;
  roles?: { value: WorkspaceRole; disabled?: boolean }[];
} = {}) {
  render(
    <AddMemberForm<WorkspaceRole>
      idPrefix="test-member"
      members={members}
      roles={roles}
      defaultRole="member"
      pending={false}
      onSubmit={onSubmit}
    />,
  );
  return { onSubmit };
}

async function pickMember(user: ReturnType<typeof userEvent.setup>, name: string) {
  await user.click(screen.getByRole("button", { name: "Add user" }));
  await user.click(screen.getByRole("option", { name }));
}

describe("AddMemberForm", () => {
  it("renders searchable member options and disables submit until a member is selected", async () => {
    const user = userEvent.setup();
    renderForm();

    const add = screen.getByRole("button", { name: "Add" });
    expect(add).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Add user" }));
    expect(screen.getByRole("option", { name: "alice" })).toBeInTheDocument();
    expect(screen.getByRole("option", { name: "bob" })).toBeInTheDocument();
    const filter = screen.getByRole("combobox", { name: "Filter options" });
    await user.type(filter, "bo");
    expect(screen.queryByRole("option", { name: "alice" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("option", { name: "bob" }));
    expect(add).toBeEnabled();
  });

  it("submits the numeric member id and selected role, then clears only on success", async () => {
    const user = userEvent.setup();
    const { onSubmit } = renderForm();

    await pickMember(user, "bob");
    await user.selectOptions(screen.getByLabelText("Role"), "admin");
    await user.click(screen.getByRole("button", { name: "Add" }));

    expect(onSubmit).toHaveBeenCalledTimes(1);
    expect(onSubmit).toHaveBeenCalledWith({ memberId: 2, role: "admin" });
    expect(screen.queryByText("bob")).not.toBeInTheDocument();
    expect(screen.getByText("Select a user…")).toBeInTheDocument();
  });

  it("keeps the member selection when the submit fails", async () => {
    const user = userEvent.setup();
    renderForm({ onSubmit: vi.fn().mockResolvedValue(false) });

    await pickMember(user, "bob");
    await user.click(screen.getByRole("button", { name: "Add" }));

    expect(screen.getByText("bob")).toBeInTheDocument();
  });

  it("renders the load error instead of the picker and forwards retry", async () => {
    const user = userEvent.setup();
    const onRetry = vi.fn();
    render(
      <AddMemberForm<WorkspaceRole>
        idPrefix="test-member"
        members={members}
        roles={[{ value: "member" }]}
        defaultRole="member"
        pending={false}
        loadError={new Error("boom")}
        onRetry={onRetry}
        onSubmit={vi.fn().mockResolvedValue(true)}
      />,
    );

    expect(screen.queryByRole("button", { name: "Add user" })).not.toBeInTheDocument();
    expect(screen.getByText("Could not load users")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(onRetry).toHaveBeenCalledTimes(1);
  });

  it("marks disabled role options", () => {
    renderForm({
      roles: [{ value: "member" }, { value: "owner", disabled: true }],
    });

    const owner = screen.getByRole("option", { name: "owner" }) as HTMLOptionElement;
    expect(owner.disabled).toBe(true);
    expect(screen.getByRole("option", { name: "member" })).toBeEnabled();
  });

  it("has no serious axe violations", async () => {
    const { container } = render(
      <AddMemberForm<WorkspaceRole>
        idPrefix="test-member"
        members={members}
        roles={[{ value: "member" }, { value: "admin" }]}
        defaultRole="member"
        pending={false}
        onSubmit={vi.fn().mockResolvedValue(true)}
      />,
    );
    await expectNoSeriousAxeViolations(container);
  });

  it("dialogs no longer own the add-member state", () => {
    // Vitest serves modules over a non-file URL, so resolve from the web cwd.
    const srcRoot = join(process.cwd(), "src");
    const read = (relative: string) => readFileSync(join(srcRoot, relative), "utf8");
    const workspaceDialog = read("pages/workspaces/workspace-sharing-dialog.tsx");
    const groupsPage = read("pages/groups/groups-page.tsx");

    for (const source of [workspaceDialog, groupsPage]) {
      expect(source).toMatch(
        /import \{[^}]*AddMemberForm[^}]*\} from "\.\.\/\.\.\/components\/ui\/add-member-form";/,
      );
      expect(source).not.toContain("setSelectedUser");
    }
    expect(groupsPage).not.toContain("setSelectedRole");
    // The workspace group-sharing form keeps its own role state (controller
    // ruling 3), so scope the role-state ratchet to the members tab.
    const membersTab = workspaceDialog.slice(
      workspaceDialog.indexOf("function MembersTab"),
      workspaceDialog.indexOf("function GroupsTab"),
    );
    expect(membersTab).not.toContain("setSelectedRole");
  });
});
