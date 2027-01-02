import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import { createElement, type ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "./endpoints";
import {
  useCreateAgent,
  useCreateMcp,
  useCreatePolicy,
  useDeleteAgent,
  useDeleteMcp,
  useDeletePolicy,
  useMcpCatalog,
  useReconnectMcp,
  useRotateAgentKey,
  useUpdateAgent,
  useUpdateMcp,
  useUpdatePolicy,
} from "./hooks";
import { QUERY_KEYS } from "./query-keys";

/**
 * Workspace-scoped hooks take an explicit `workspaceId` instead of reading the
 * React workspace context, so they are testable without `WorkspaceProvider`.
 */
const mocks = vi.hoisted(() => ({
  me: { data: { role: "member" } } as { data: { role: string } | null },
}));

vi.mock("./me", () => ({ useMe: () => mocks.me }));
vi.mock("./endpoints");

let activeClient: QueryClient;

function Wrapper({ children }: { children: ReactNode }) {
  return createElement(QueryClientProvider, { client: activeClient }, children);
}

function createClient() {
  activeClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return activeClient;
}

function cacheKeys(client: QueryClient) {
  return client
    .getQueryCache()
    .getAll()
    .map((query) => query.queryKey);
}

beforeEach(() => {
  vi.clearAllMocks();
  mocks.me = { data: { role: "member" } };
  vi.mocked(api.listUserMcpCatalog).mockResolvedValue([]);
  vi.mocked(api.listMcpCatalog).mockResolvedValue([]);
});

describe("hooks.ts signature ratchet", () => {
  const here = dirname(fileURLToPath(import.meta.url));
  const source = readFileSync(resolve(here, "hooks.ts"), "utf8");

  const workspaceScopedHooks = [
    "useMcpCatalog",
    "useCreateMcp",
    "useUpdateMcp",
    "useDeleteMcp",
    "useTestMcp",
    "usePreflightMcp",
    "useReconnectMcp",
    "usePullMcpImage",
    "useCreatePolicy",
    "useUpdatePolicy",
    "useDeletePolicy",
    "useCreateAgent",
    "useUpdateAgent",
    "useDeleteAgent",
    "useRotateAgentKey",
  ];

  it("declares workspaceId: number | undefined for every workspace-scoped hook", () => {
    for (const name of workspaceScopedHooks) {
      const declaration = source.match(new RegExp(`export function ${name}\\(([^)]*)\\)`));
      expect(declaration, `${name} is declared in hooks.ts`).not.toBeNull();
      expect(declaration?.[1], name).toMatch(/workspaceId: number \| undefined/);
    }
  });
});

describe("workspace-scoped hooks take an explicit workspaceId", () => {
  it("useMcpCatalog(7) uses the explicit workspace key", async () => {
    const client = createClient();
    renderHook(() => useMcpCatalog(7), { wrapper: Wrapper });

    await waitFor(() => expect(api.listUserMcpCatalog).toHaveBeenCalledWith(7, expect.anything()));
    // TanStack Query v5 does not expose the key on the observer result, so the
    // cache is the observable proof that the explicit id built the key.
    expect(cacheKeys(client)).toContainEqual(QUERY_KEYS.mcpCatalogEntries(7));
    expect(api.listMcpCatalog).not.toHaveBeenCalled();
  });

  it("useMcpCatalog(undefined) is disabled for non-admins", () => {
    const client = createClient();
    const { result } = renderHook(() => useMcpCatalog(undefined), { wrapper: Wrapper });

    expect(cacheKeys(client)).toContainEqual(QUERY_KEYS.mcpCatalogEntries(0));
    expect(result.current.fetchStatus).toBe("idle");
    expect(api.listUserMcpCatalog).not.toHaveBeenCalled();
  });

  it("useMcpCatalog(undefined) uses the global catalog for admins", async () => {
    mocks.me = { data: { role: "admin" } };
    const client = createClient();
    renderHook(() => useMcpCatalog(undefined), { wrapper: Wrapper });

    await waitFor(() => expect(api.listMcpCatalog).toHaveBeenCalled());
    expect(cacheKeys(client)).toContainEqual(QUERY_KEYS.mcpCatalogEntries("global"));
    expect(api.listUserMcpCatalog).not.toHaveBeenCalled();
  });

  it("useCreateMcp(undefined) invalidates nothing", async () => {
    const client = createClient();
    const invalidate = vi.spyOn(client, "invalidateQueries");
    const { result } = renderHook(() => useCreateMcp(undefined), { wrapper: Wrapper });

    await act(async () => {
      await result.current.mutateAsync(undefined as never);
    });

    expect(invalidate).not.toHaveBeenCalled();
  });

  it("workspace-scoped mutations invalidate their scoped query key", async () => {
    const cases = [
      {
        name: "useCreateMcp",
        render: () => renderHook(() => useCreateMcp(7), { wrapper: Wrapper }),
        mutate: (result: { current: { mutateAsync: (v: never) => Promise<unknown> } }) =>
          result.current.mutateAsync(undefined as never),
        key: QUERY_KEYS.mcps(7),
      },
      {
        name: "useUpdateMcp",
        render: () => renderHook(() => useUpdateMcp(7), { wrapper: Wrapper }),
        mutate: (result: { current: { mutateAsync: (v: never) => Promise<unknown> } }) =>
          result.current.mutateAsync({ id: 3, body: {} } as never),
        key: QUERY_KEYS.mcps(7),
      },
      {
        name: "useDeleteMcp",
        render: () => renderHook(() => useDeleteMcp(7), { wrapper: Wrapper }),
        mutate: (result: { current: { mutateAsync: (v: never) => Promise<unknown> } }) =>
          result.current.mutateAsync(3 as never),
        key: QUERY_KEYS.mcps(7),
      },
      {
        name: "useCreatePolicy",
        render: () => renderHook(() => useCreatePolicy(7), { wrapper: Wrapper }),
        mutate: (result: { current: { mutateAsync: (v: never) => Promise<unknown> } }) =>
          result.current.mutateAsync(undefined as never),
        key: QUERY_KEYS.policies(7),
      },
      {
        name: "useUpdatePolicy",
        render: () => renderHook(() => useUpdatePolicy(7), { wrapper: Wrapper }),
        mutate: (result: { current: { mutateAsync: (v: never) => Promise<unknown> } }) =>
          result.current.mutateAsync({ id: 3, body: {} } as never),
        key: QUERY_KEYS.policies(7),
      },
      {
        name: "useDeletePolicy",
        render: () => renderHook(() => useDeletePolicy(7), { wrapper: Wrapper }),
        mutate: (result: { current: { mutateAsync: (v: never) => Promise<unknown> } }) =>
          result.current.mutateAsync(3 as never),
        key: QUERY_KEYS.policies(7),
      },
      {
        name: "useCreateAgent",
        render: () => renderHook(() => useCreateAgent(7), { wrapper: Wrapper }),
        mutate: (result: { current: { mutateAsync: (v: never) => Promise<unknown> } }) =>
          result.current.mutateAsync(undefined as never),
        key: QUERY_KEYS.agents(7),
      },
      {
        name: "useUpdateAgent",
        render: () => renderHook(() => useUpdateAgent(7), { wrapper: Wrapper }),
        mutate: (result: { current: { mutateAsync: (v: never) => Promise<unknown> } }) =>
          result.current.mutateAsync({ id: 3, body: {} } as never),
        key: QUERY_KEYS.agents(7),
      },
      {
        name: "useDeleteAgent",
        render: () => renderHook(() => useDeleteAgent(7), { wrapper: Wrapper }),
        mutate: (result: { current: { mutateAsync: (v: never) => Promise<unknown> } }) =>
          result.current.mutateAsync(3 as never),
        key: QUERY_KEYS.agents(7),
      },
      {
        name: "useRotateAgentKey",
        render: () => renderHook(() => useRotateAgentKey(7), { wrapper: Wrapper }),
        mutate: (result: { current: { mutateAsync: (v: never) => Promise<unknown> } }) =>
          result.current.mutateAsync(3 as never),
        key: QUERY_KEYS.agents(7),
      },
      {
        name: "useReconnectMcp",
        render: () => renderHook(() => useReconnectMcp(7), { wrapper: Wrapper }),
        mutate: (result: { current: { mutateAsync: (v: never) => Promise<unknown> } }) =>
          result.current.mutateAsync(5 as never),
        key: QUERY_KEYS.mcps(7),
      },
    ] as const;

    for (const entry of cases) {
      const client = createClient();
      const invalidate = vi.spyOn(client, "invalidateQueries");
      const { result } = entry.render();
      await act(async () => {
        await entry.mutate(result);
      });
      const invalidated = invalidate.mock.calls.some(
        ([options]) =>
          JSON.stringify((options as { queryKey?: unknown } | undefined)?.queryKey) ===
          JSON.stringify(entry.key),
      );
      expect(invalidated, entry.name).toBe(true);
      invalidate.mockRestore();
    }
  });
});
