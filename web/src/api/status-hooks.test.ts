import { focusManager, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook } from "@testing-library/react";
import { createElement, type ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "./endpoints";
import { useHealth, useReadyz } from "./hooks";
import type { ReadyzOut } from "./types";

vi.mock("./endpoints");

const READY: ReadyzOut = {
  status: "ready",
  checks: { database: "ok", manager: "ok", audit: "ok" },
};

let client: QueryClient;

function Wrapper({ children }: { children: ReactNode }) {
  return createElement(QueryClientProvider, { client }, children);
}

beforeEach(() => {
  vi.clearAllMocks();
  // Focus refetching would mask the interval's own visible-only gate.
  client = new QueryClient({
    defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false } },
  });
  vi.mocked(api.readyz).mockResolvedValue(READY);
  vi.mocked(api.health).mockResolvedValue({ status: "ok", mcps: [] });
});

afterEach(() => {
  focusManager.setFocused(true);
  vi.useRealTimers();
});

describe("system status polling", () => {
  it("useReadyz polls every 30s, pauses while hidden and stops after unmount", async () => {
    vi.useFakeTimers();
    const { unmount } = renderHook(() => useReadyz(), { wrapper: Wrapper });

    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(api.readyz).toHaveBeenCalledTimes(1);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(30_000);
    });
    expect(api.readyz).toHaveBeenCalledTimes(2);

    // Hidden tab: the interval still ticks but must not refetch.
    focusManager.setFocused(false);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(30_000);
    });
    expect(api.readyz).toHaveBeenCalledTimes(2);

    // Visible again: polling resumes on the next tick.
    focusManager.setFocused(true);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(30_000);
    });
    expect(api.readyz).toHaveBeenCalledTimes(3);

    unmount();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(90_000);
    });
    expect(api.readyz).toHaveBeenCalledTimes(3);
  });

  it("useHealth polls every 30s while enabled", async () => {
    vi.useFakeTimers();
    const { unmount } = renderHook(() => useHealth(), { wrapper: Wrapper });

    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(api.health).toHaveBeenCalledTimes(1);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(30_000);
    });
    expect(api.health).toHaveBeenCalledTimes(2);
    unmount();
  });

  it("useHealth stays idle when disabled (non-admin)", async () => {
    vi.useFakeTimers();
    const { unmount } = renderHook(() => useHealth(30_000, false), { wrapper: Wrapper });

    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(api.health).not.toHaveBeenCalled();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(60_000);
    });
    expect(api.health).not.toHaveBeenCalled();
    unmount();
  });
});
