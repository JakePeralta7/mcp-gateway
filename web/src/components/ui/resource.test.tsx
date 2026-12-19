import { expectNoSeriousAxeViolations } from "@jakeperalta7/ui-components/test/axe";
import { act, render, renderHook, screen } from "@testing-library/react";
import { toast } from "sonner";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ResourceCard, useKeyedAsyncAction } from "./resource";

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

interface Row {
  id: number;
  name: string;
}

const columns = [{ id: "name", header: "Name", sortable: true, cell: (row: Row) => row.name }];

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

describe("ResourceCard", () => {
  it("renders a captioned, sortable table with no serious axe violations", async () => {
    const { container } = render(
      <ResourceCard<Row>
        title="Agents"
        caption="Agents in this workspace"
        countLabel="2 agents"
        columns={columns}
        data={[
          { id: 1, name: "alpha" },
          { id: 2, name: "beta" },
        ]}
        keyExtractor={(row) => row.id}
        density="compact"
      />,
    );

    expect(screen.getByText("Agents in this workspace")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Sort by Name" })).toBeInTheDocument();
    expect(screen.getByRole("cell", { name: "alpha" })).toBeInTheDocument();

    await expectNoSeriousAxeViolations(container);
  });
});

describe("useKeyedAsyncAction", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("tracks concurrent keys independently", async () => {
    const a = deferred<string>();
    const b = deferred<string>();
    const sources: Record<string, Promise<string>> = { a: a.promise, b: b.promise };
    const { result } = renderHook(() =>
      useKeyedAsyncAction(
        (key: string) => sources[key],
        () => null,
      ),
    );

    let pa!: Promise<string | undefined>;
    let pb!: Promise<string | undefined>;
    act(() => {
      pa = result.current.run("a");
      pb = result.current.run("b");
    });

    expect(result.current.isBusy("a")).toBe(true);
    expect(result.current.isBusy("b")).toBe(true);

    await act(async () => {
      a.resolve("A");
      await pa;
    });
    expect(result.current.isBusy("a")).toBe(false);
    expect(result.current.isBusy("b")).toBe(true);

    await act(async () => {
      b.resolve("B");
      await pb;
    });
    expect(result.current.isBusy("b")).toBe(false);
  });

  it("emits a success notice with its description", async () => {
    const { result } = renderHook(() =>
      useKeyedAsyncAction(
        async (key: string) => key.toUpperCase(),
        () => ({ message: "done", description: "detail" }),
      ),
    );

    await act(async () => {
      await result.current.run("a");
    });

    expect(toast.success).toHaveBeenCalledWith("done", { description: "detail" });
  });

  it("routes an error-variant notice through toast.error", async () => {
    const { result } = renderHook(() =>
      useKeyedAsyncAction(
        async (_key: string) => 1,
        () => ({ message: "nope", variant: "error" as const }),
      ),
    );

    await act(async () => {
      await result.current.run("a");
    });

    expect(toast.error).toHaveBeenCalledWith("nope", undefined);
    expect(toast.success).not.toHaveBeenCalled();
  });

  it("stays silent when the notice is null", async () => {
    const { result } = renderHook(() =>
      useKeyedAsyncAction(
        async (_key: string) => 1,
        () => null,
      ),
    );

    await act(async () => {
      await result.current.run("a");
    });

    expect(toast.success).not.toHaveBeenCalled();
    expect(toast.error).not.toHaveBeenCalled();
  });

  it("clears the busy flag and toasts the failure when the action rejects", async () => {
    const { result } = renderHook(() =>
      useKeyedAsyncAction(
        async (_key: string) => {
          throw new Error("boom");
        },
        () => null,
        "Failed",
      ),
    );

    let outcome: unknown;
    await act(async () => {
      outcome = await result.current.run("a");
    });

    expect(outcome).toBeUndefined();
    expect(toast.error).toHaveBeenCalledWith("Failed", { description: "boom" });
    expect(result.current.isBusy("a")).toBe(false);
  });

  it("rethrows without toasting when rethrow is set", async () => {
    const { result } = renderHook(() =>
      useKeyedAsyncAction(
        async (_key: string) => {
          throw new Error("boom");
        },
        () => null,
        "Failed",
        { rethrow: true },
      ),
    );

    await act(async () => {
      await expect(result.current.run("a")).rejects.toThrow("boom");
    });

    expect(toast.success).not.toHaveBeenCalled();
    expect(toast.error).not.toHaveBeenCalled();
    expect(result.current.isBusy("a")).toBe(false);
  });

  it("is idle before the first run", () => {
    const { result } = renderHook(() =>
      useKeyedAsyncAction(
        async (_key: string) => 1,
        () => null,
      ),
    );

    expect(result.current.isBusy("a")).toBe(false);
  });
});
