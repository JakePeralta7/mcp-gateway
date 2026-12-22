import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { TrustedCADetailOut, TrustedCAOut } from "../../api/types";
import { TrustedCAsPage } from "./trusted-cas-page";

const mocks = vi.hoisted(() => ({
  cas: [] as TrustedCAOut[],
  getDetail: vi.fn(),
  refetch: vi.fn(),
}));

vi.mock("../../api/hooks", () => ({
  useTrustedCAs: () => ({
    data: mocks.cas,
    isLoading: false,
    isError: false,
    error: null,
    refetch: mocks.refetch,
  }),
  useCreateTrustedCA: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useDeleteTrustedCA: () => ({ mutateAsync: vi.fn(), isPending: false }),
}));

vi.mock("../../api/endpoints", () => ({
  getTrustedCA: (...args: unknown[]) => mocks.getDetail(...args),
}));

const CA: TrustedCAOut = {
  id: 1,
  name: "Test CA",
  fingerprint: "abcdef0123456789abcdef0123456789abcdef0123456789abcdef0123456789",
  created_at: "2026-01-02T03:04:05Z",
};

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((res) => {
    resolve = res;
  });
  return { promise, resolve };
}

beforeEach(() => {
  mocks.cas = [CA];
  mocks.getDetail.mockReset();
  mocks.refetch.mockReset();
});

describe("TrustedCAsPage", () => {
  it("renders a mobile card with identity and the same actions", () => {
    render(<TrustedCAsPage />);

    const cards = document.querySelector("ul");
    expect(cards).not.toBeNull();
    const card = within(cards as HTMLElement);
    expect(card.getByText("Test CA")).toBeInTheDocument();
    expect(card.getByText(/abcdef0123456789…/)).toBeInTheDocument();
    expect(card.getByRole("button", { name: "View Test CA certificate" })).toBeInTheDocument();
    expect(card.getByRole("button", { name: "Delete Test CA" })).toBeInTheDocument();
  });

  it("shows a loading state inside the detail dialog before the certificate resolves", async () => {
    const user = userEvent.setup();
    const pending = deferred<TrustedCADetailOut>();
    mocks.getDetail.mockReturnValue(pending.promise);
    render(<TrustedCAsPage />);

    await user.click(screen.getAllByRole("button", { name: "View Test CA certificate" })[0]);

    const dialog = await screen.findByRole("dialog", { name: "Loading certificate…" });
    expect(within(dialog).getByRole("status")).toBeInTheDocument();
    expect(mocks.getDetail).toHaveBeenCalledWith(1);

    pending.resolve({
      id: 1,
      name: "Test CA",
      fingerprint: "full-fingerprint",
      content: "-----BEGIN CERTIFICATE-----",
      created_at: "2026-01-02T03:04:05Z",
    });

    expect(await screen.findByText("full-fingerprint")).toBeInTheDocument();
  });
});
