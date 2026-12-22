import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ApiTokenOut } from "../../api/types";
import { ApiAccessPage } from "./api-access-page";

const mocks = vi.hoisted(() => ({
  tokens: [] as ApiTokenOut[],
  revoke: vi.fn(),
  rotate: vi.fn(),
  refetch: vi.fn(),
}));

vi.mock("../../api/hooks", () => ({
  useApiTokens: () => ({
    data: mocks.tokens,
    isLoading: false,
    isError: false,
    error: null,
    refetch: mocks.refetch,
  }),
  useCreateApiToken: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useRevokeApiToken: () => ({ mutateAsync: mocks.revoke, isPending: false }),
  useRotateApiToken: () => ({ mutateAsync: mocks.rotate, isPending: false }),
}));

const TOKEN: ApiTokenOut = {
  id: 1,
  name: "ci token",
  prefix: "mcp_ab",
  scopes: ["read", "write"],
  owner_type: "admin",
  expires_at: "2027-01-02T03:04:05Z",
  created_at: "2026-01-02T03:04:05Z",
  last_used_at: null,
  revoked_at: null,
  rotation_due: false,
  rotation_reasons: [],
  updated_at: "2026-01-02T03:04:05Z",
  age_days: 1,
  days_until_expiry: 300,
};

beforeEach(() => {
  mocks.tokens = [TOKEN];
  mocks.revoke.mockReset().mockResolvedValue(undefined);
  mocks.rotate.mockReset().mockResolvedValue({
    id: 2,
    name: "ci token",
    prefix: "mcp_cd",
    token: "secret-once",
  });
  mocks.refetch.mockReset();
});

describe("ApiAccessPage", () => {
  it("renders token rows and mobile cards with status", () => {
    render(<ApiAccessPage />);

    expect(screen.getAllByText("ci token").length).toBeGreaterThan(0);
    const cards = document.querySelector("ul");
    expect(cards).not.toBeNull();
    const card = within(cards as HTMLElement);
    expect(card.getByText("ci token")).toBeInTheDocument();
    expect(card.getByText("active")).toBeInTheDocument();
    expect(card.getByText("read, write")).toBeInTheDocument();
    expect(card.getByRole("button", { name: "Rotate ci token" })).toBeInTheDocument();
    expect(card.getByRole("button", { name: "Revoke ci token" })).toBeInTheDocument();
  });

  it("rotates from the card and reveals the new token once", async () => {
    const user = userEvent.setup();
    render(<ApiAccessPage />);
    const card = within(document.querySelector("ul") as HTMLElement);

    await user.click(card.getByRole("button", { name: "Rotate ci token" }));
    const confirm = await screen.findByRole("dialog", { name: "Rotate ci token?" });
    await user.click(within(confirm).getByRole("button", { name: "Rotate token" }));

    expect(mocks.rotate).toHaveBeenCalledWith(1);
    const reveal = await screen.findByRole("dialog", { name: "Token for ci token" });
    expect(within(reveal).getByText("secret-once")).toBeInTheDocument();
    expect(within(reveal).getByRole("button", { name: "Copy token" })).toBeInTheDocument();
  });

  it("revokes from the card after confirmation", async () => {
    const user = userEvent.setup();
    render(<ApiAccessPage />);
    const card = within(document.querySelector("ul") as HTMLElement);

    await user.click(card.getByRole("button", { name: "Revoke ci token" }));
    const confirm = await screen.findByRole("dialog", { name: "Revoke ci token?" });
    await user.click(within(confirm).getByRole("button", { name: "Revoke token" }));

    expect(mocks.revoke).toHaveBeenCalledWith(1);
  });

  it("hides actions for inactive tokens", () => {
    mocks.tokens = [{ ...TOKEN, revoked_at: "2026-02-02T00:00:00Z" }];
    render(<ApiAccessPage />);

    const card = within(document.querySelector("ul") as HTMLElement);
    expect(card.getByText("revoked")).toBeInTheDocument();
    expect(card.queryByRole("button", { name: "Rotate ci token" })).not.toBeInTheDocument();
    expect(card.queryByRole("button", { name: "Revoke ci token" })).not.toBeInTheDocument();
  });
});
