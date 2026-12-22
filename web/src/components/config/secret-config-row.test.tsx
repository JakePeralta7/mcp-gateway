import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { ConfigEntryOut } from "../../api/types";
import { KEEP_SECRET, SecretConfigRow } from "./secret-config-row";

function entry(overrides: Partial<ConfigEntryOut> = {}): ConfigEntryOut {
  return {
    key: "oidc_client_secret",
    value: null,
    effective_value: null,
    type: "string",
    section: "sso-oidc",
    section_label: "SSO / OIDC",
    description: "Provider client secret",
    label: "OIDC client secret",
    order: 1,
    wizard_group: null,
    visible_when: null,
    ui_group: "secrets",
    ui_group_label: "Secrets",
    ui_group_order: 0,
    advanced: false,
    default: null,
    secret: true,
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
    configured: true,
    hint: "abcd",
    ...overrides,
  };
}

function renderRow(draft = KEEP_SECRET, overrides: Partial<ConfigEntryOut> = {}) {
  const handlers = { onEdit: vi.fn(), onClear: vi.fn(), onCancel: vi.fn() };
  render(<SecretConfigRow entry={entry(overrides)} draft={draft} {...handlers} />);
  return handlers;
}

describe("SecretConfigRow draft states", () => {
  it("shows configured state and immediate actions when nothing is pending", () => {
    const handlers = renderRow();
    expect(screen.getByText("Configured")).toBeInTheDocument();
    expect(screen.getByText("ends in abcd")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Rotate secret OIDC client secret" }));
    fireEvent.click(screen.getByRole("button", { name: "Clear secret OIDC client secret" }));
    expect(handlers.onEdit).toHaveBeenCalled();
    expect(handlers.onClear).toHaveBeenCalled();
  });

  it("reports a pending replacement as configured without leaking the stored hint", () => {
    const handlers = renderRow({ action: "replace", value: "new-secret" });
    expect(screen.getByText("Configured")).toBeInTheDocument();
    expect(screen.queryByText("ends in abcd")).not.toBeInTheDocument();
    expect(screen.getByText("Replacement pending: saved with this section.")).toBeInTheDocument();
    expect(screen.queryByText("new-secret")).not.toBeInTheDocument();
    fireEvent.click(
      screen.getByRole("button", { name: "Cancel pending change to secret OIDC client secret" }),
    );
    expect(handlers.onCancel).toHaveBeenCalled();
  });

  it("reports a pending clear as not set and offers to set it again", () => {
    renderRow({ action: "clear" });
    expect(screen.getByText("Not set")).toBeInTheDocument();
    expect(screen.getByText("Will be cleared when this section is saved.")).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Edit pending secret OIDC client secret" }),
    ).toHaveTextContent("Set");
  });
});
