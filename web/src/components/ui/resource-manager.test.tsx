import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { type ResourceManagerDescriptor, ResourceManagerPage } from "./resource-manager";

interface Row {
  id: number;
  name: string;
}

interface Detail {
  id: number;
  name: string;
}

const mocks = vi.hoisted(() => ({ fetchDetail: vi.fn() }));

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((res) => {
    resolve = res;
  });
  return { promise, resolve };
}

function descriptor(): ResourceManagerDescriptor<Row, never, Detail> {
  return {
    page: { title: "Widgets", addLabel: "Add widget" },
    list: {
      useList: () => ({
        data: [{ id: 1, name: "Alpha" }],
        isLoading: false,
        isError: false,
        error: null,
        refetch: vi.fn(),
      }),
      columns: [{ id: "name", header: "Name", cell: (row) => row.name }],
      keyExtractor: (row) => row.id,
      cardTitle: "Widgets",
      caption: "Widgets",
      emptyState: <p>No widgets</p>,
      errorTitle: "Could not load widgets",
      actions: (row, controls) => (
        <button type="button" onClick={() => controls.view(row.id)}>
          View {row.name}
        </button>
      ),
    },
    detail: {
      fetch: mocks.fetchDetail,
      title: (detail) => `Detail ${detail.name}`,
      loadingLabel: "Loading widget…",
      failureToast: "Could not load widget",
      content: (detail) => <p>{detail.name} content</p>,
    },
  };
}

beforeEach(() => {
  mocks.fetchDetail.mockReset();
});

describe("ResourceManagerPage detail dialog", () => {
  it("does not reopen when a late response arrives after the dialog is closed", async () => {
    const user = userEvent.setup();
    const pending = deferred<Detail>();
    mocks.fetchDetail.mockReturnValue(pending.promise);
    render(<ResourceManagerPage descriptor={descriptor()} />);

    await user.click(screen.getByRole("button", { name: "View Alpha" }));
    const dialog = await screen.findByRole("dialog", { name: "Loading widget…" });
    await user.click(within(dialog).getByRole("button", { name: "Close" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());

    await act(async () => {
      pending.resolve({ id: 1, name: "Alpha" });
    });

    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.queryByText("Alpha content")).not.toBeInTheDocument();
  });

  it("opens the resolved detail in the dialog", async () => {
    const user = userEvent.setup();
    mocks.fetchDetail.mockResolvedValue({ id: 1, name: "Alpha" });
    render(<ResourceManagerPage descriptor={descriptor()} />);

    await user.click(screen.getByRole("button", { name: "View Alpha" }));

    const dialog = await screen.findByRole("dialog", { name: "Detail Alpha" });
    expect(within(dialog).getByText("Alpha content")).toBeInTheDocument();
  });
});
