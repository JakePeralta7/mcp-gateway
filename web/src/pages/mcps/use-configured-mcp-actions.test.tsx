import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { act, renderHook } from "@testing-library/react";
import { toast } from "sonner";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { McpOut } from "../../api/types";
import { useConfiguredMcpActions } from "./use-configured-mcp-actions";

vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

const mutations = vi.hoisted(() => ({
  update: { mutateAsync: vi.fn() },
  remove: { mutateAsync: vi.fn() },
  preflight: { mutateAsync: vi.fn() },
  test: { mutateAsync: vi.fn() },
  reconnect: { mutateAsync: vi.fn() },
  pull: { mutateAsync: vi.fn() },
}));

vi.mock("../../api/hooks", () => ({
  useUpdateMcp: () => mutations.update,
  useDeleteMcp: () => mutations.remove,
  usePreflightMcp: () => mutations.preflight,
  useTestMcp: () => mutations.test,
  useReconnectMcp: () => mutations.reconnect,
  usePullMcpImage: () => mutations.pull,
}));

function mcp(overrides: Partial<McpOut> = {}): McpOut {
  const name = overrides.name ?? "alpha";
  return {
    id: 1,
    name,
    description: `${name} service`,
    catalog_key: name,
    endpoint: `http://${name}`,
    enabled: true,
    status: "connected",
    phase: null,
    tool_count: 3,
    last_seen: 1_800_000_000,
    diagnostic: null,
    error: null,
    image: "example/alpha:latest",
    command: [],
    persistent: false,
    data_path: null,
    env: [],
    workspace_id: 1,
    ...overrides,
  } as McpOut;
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function renderActions(canManage = true) {
  return renderHook(() => useConfiguredMcpActions({ workspaceId: 1, canManage }));
}

beforeEach(() => {
  vi.clearAllMocks();
});

describe("useConfiguredMcpActions", () => {
  it("marks only the acting row busy while a toggle is pending", async () => {
    const pending = deferred<unknown>();
    mutations.update.mutateAsync.mockReturnValue(pending.promise);
    const { result } = renderActions();
    const one = mcp({ id: 1, name: "alpha" });

    let run!: Promise<void>;
    act(() => {
      run = result.current.applyEnabled(one, false);
    });

    expect(result.current.isBusy(1, "toggle")).toBe(true);
    expect(result.current.isRowBusy(1)).toBe(true);
    expect(result.current.isBusy(2, "toggle")).toBe(false);

    await act(async () => {
      pending.resolve(undefined);
      await run;
    });
    expect(result.current.isBusy(1, "toggle")).toBe(false);
    expect(result.current.isRowBusy(1)).toBe(false);
  });

  it("runs the same action on two rows concurrently", async () => {
    const first = deferred<{ ok: boolean; diagnostic: { message: string } }>();
    const second = deferred<{ ok: boolean; diagnostic: { message: string } }>();
    mutations.preflight.mutateAsync.mockImplementation((id: number) =>
      id === 1 ? first.promise : second.promise,
    );
    const { result } = renderActions();

    let runFirst!: Promise<void>;
    let runSecond!: Promise<void>;
    act(() => {
      runFirst = result.current.runPreflight(mcp({ id: 1, name: "alpha" }));
      runSecond = result.current.runPreflight(mcp({ id: 2, name: "beta" }));
    });

    expect(result.current.isBusy(1, "preflight")).toBe(true);
    expect(result.current.isBusy(2, "preflight")).toBe(true);

    await act(async () => {
      first.resolve({ ok: true, diagnostic: { message: "fine" } });
      await runFirst;
    });
    expect(result.current.isBusy(1, "preflight")).toBe(false);
    expect(result.current.isBusy(2, "preflight")).toBe(true);

    await act(async () => {
      second.resolve({ ok: true, diagnostic: { message: "fine" } });
      await runSecond;
    });
    expect(result.current.isBusy(2, "preflight")).toBe(false);
  });

  it("preflight success records the last op and toasts success", async () => {
    mutations.preflight.mutateAsync.mockResolvedValue({
      ok: true,
      diagnostic: { message: "fine" },
    });
    const { result } = renderActions();

    await act(async () => {
      await result.current.runPreflight(mcp({ id: 1, name: "alpha" }));
    });

    expect(result.current.lastOps[1]).toEqual({
      kind: "preflight",
      ok: true,
      at: expect.any(Number),
      summary: "Preflight passed",
      detail: "fine",
    });
    expect(toast.success).toHaveBeenCalledWith("alpha: preflight OK", { description: "fine" });
  });

  it("preflight failure response records the code and toasts an error", async () => {
    mutations.preflight.mutateAsync.mockResolvedValue({
      ok: false,
      diagnostic: { code: "run_failed", message: "boom" },
    });
    const { result } = renderActions();

    await act(async () => {
      await result.current.runPreflight(mcp({ id: 1, name: "alpha" }));
    });

    expect(result.current.lastOps[1]?.summary).toBe("Preflight failed (run_failed)");
    expect(toast.error).toHaveBeenCalledWith("alpha: preflight failed", { description: "boom" });
  });

  it("test, pull and reconnect keep their summaries and toasts", async () => {
    const { result } = renderActions();
    const alpha = mcp({ id: 1, name: "alpha" });

    mutations.test.mutateAsync.mockResolvedValue({
      ok: true,
      tools: ["a", "b", "c"],
      diagnostic: { message: "m" },
    });
    await act(async () => {
      await result.current.runTest(alpha);
    });
    expect(result.current.lastOps[1]?.summary).toBe("Test passed (3 tools)");
    expect(toast.success).toHaveBeenCalledWith("alpha: connection OK", {
      description: "3 tools available",
    });

    mutations.pull.mutateAsync.mockResolvedValue({ id: 1, image: "img", status: "pulled" });
    await act(async () => {
      await result.current.runPull(alpha);
    });
    expect(result.current.lastOps[1]?.summary).toBe("Image pulled: img");
    expect(toast.success).toHaveBeenCalledWith("alpha: image pulled", { description: "img" });

    mutations.reconnect.mutateAsync.mockResolvedValue({ id: 1, status: "connected" });
    await act(async () => {
      await result.current.runReconnect(alpha);
    });
    expect(result.current.lastOps[1]?.summary).toBe("Reconnect requested (status: connected)");
    expect(toast.success).toHaveBeenCalledWith("alpha: reconnect requested", {
      description: "Status: connected",
    });
  });

  it("mutation errors keep the existing failure titles", async () => {
    mutations.preflight.mutateAsync.mockRejectedValue(new Error("boom"));
    const { result } = renderActions();

    await act(async () => {
      await result.current.runPreflight(mcp({ id: 1, name: "alpha" }));
    });

    expect(toast.error).toHaveBeenCalledWith("Preflight failed", { description: "boom" });
    expect(result.current.isBusy(1, "preflight")).toBe(false);
  });

  it("does nothing when the caller cannot manage MCPs", async () => {
    const { result } = renderActions(false);
    const alpha = mcp({ id: 1, name: "alpha" });

    await act(async () => {
      await result.current.applyEnabled(alpha, false);
      result.current.onToggleEnabled(alpha, false);
    });

    expect(mutations.update.mutateAsync).not.toHaveBeenCalled();
    expect(result.current.isBusy(1, "toggle")).toBe(false);
    expect(result.current.isRowBusy(1)).toBe(false);
    expect(toast.success).not.toHaveBeenCalled();
    expect(toast.error).not.toHaveBeenCalled();
  });

  it("delete exposes busy state and rethrows errors", async () => {
    const pending = deferred<unknown>();
    mutations.remove.mutateAsync.mockReturnValue(pending.promise);
    const { result } = renderActions();

    let run!: Promise<unknown>;
    act(() => {
      run = result.current.runDelete(1);
    });
    expect(result.current.isBusy(1, "delete")).toBe(true);
    expect(result.current.isRowBusy(1)).toBe(true);

    await act(async () => {
      pending.reject(new Error("boom"));
      await expect(run).rejects.toThrow("boom");
    });
    expect(result.current.isBusy(1, "delete")).toBe(false);
    expect(toast.success).not.toHaveBeenCalled();
  });

  it("the actions hook delegates to the per-row helper instead of toast", () => {
    const source = readFileSync(
      resolve(process.cwd(), "src/pages/mcps/use-configured-mcp-actions.ts"),
      "utf8",
    );
    expect(source).toContain("useKeyedAsyncAction");
    expect(source).not.toContain('from "sonner"');
    expect(source).not.toContain("toast.");
    expect(source).not.toContain("errorDetail");
  });
});
