import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook } from "@testing-library/react";
import { createElement, type ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "./endpoints";
import { useMcps } from "./hooks";

vi.mock("./me", () => ({ useMe: () => ({ data: { role: "member" } }) }));
vi.mock("./endpoints");

let client: QueryClient;

function Wrapper({ children }: { children: ReactNode }) {
  return createElement(QueryClientProvider, { client }, children);
}

beforeEach(() => {
  vi.clearAllMocks();
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  vi.mocked(api.listUserMcps).mockResolvedValue([]);
});

afterEach(() => {
  vi.useRealTimers();
});

describe("useMcps refresh cadence", () => {
  it("refetches on the configured interval", async () => {
    vi.useFakeTimers();
    renderHook(() => useMcps(7, { refetchInterval: 20_000 }), { wrapper: Wrapper });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(api.listUserMcps).toHaveBeenCalledTimes(1);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(20_000);
    });
    expect(api.listUserMcps).toHaveBeenCalledTimes(2);
  });

  it("does not refetch when no interval is configured", async () => {
    vi.useFakeTimers();
    renderHook(() => useMcps(7), { wrapper: Wrapper });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(api.listUserMcps).toHaveBeenCalledTimes(1);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(60_000);
    });
    expect(api.listUserMcps).toHaveBeenCalledTimes(1);
  });
});
