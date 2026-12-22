import { useState } from "react";
import {
  useDeleteMcp,
  usePreflightMcp,
  usePullMcpImage,
  useReconnectMcp,
  useTestMcp,
  useUpdateMcp,
} from "../../api/hooks";
import type { McpOut } from "../../api/types";
import { useKeyedAsyncAction } from "../../components/ui/resource";
import type { ActionKey, LastOp } from "./configured-types";
import { isConnected, isRetrying } from "./mcp-health";

/** Compact tool-name list for toasts; the diagnostics panel renders them all. */
function toolNamesSummary(tools: string[]): string {
  if (tools.length === 0) return "No tools returned";
  if (tools.length <= 6) return tools.join(", ");
  return `${tools.slice(0, 6).join(", ")} +${tools.length - 6} more`;
}

export function useConfiguredMcpActions(input: { workspaceId: number; canManage: boolean }): {
  disableTarget: McpOut | null;
  setDisableTarget: (mcp: McpOut | null) => void;
  lastOps: Record<number, LastOp>;
  isBusy: (id: number, action: ActionKey) => boolean;
  isRowBusy: (id: number) => boolean;
  applyEnabled: (mcp: McpOut, enabled: boolean) => Promise<void>;
  onToggleEnabled: (mcp: McpOut, enabled: boolean) => void;
  runPreflight: (mcp: McpOut) => Promise<void>;
  runTest: (mcp: McpOut) => Promise<void>;
  runPull: (mcp: McpOut) => Promise<void>;
  runReconnect: (mcp: McpOut) => Promise<void>;
  runDelete: (id: number) => Promise<unknown>;
} {
  const { workspaceId, canManage } = input;
  const updateMcp = useUpdateMcp(workspaceId);
  const deleteMcp = useDeleteMcp(workspaceId);
  const preflightMcp = usePreflightMcp(workspaceId);
  const testMcp = useTestMcp(workspaceId);
  const reconnectMcp = useReconnectMcp(workspaceId);
  const pullMcpImage = usePullMcpImage(workspaceId);

  const [disableTarget, setDisableTarget] = useState<McpOut | null>(null);
  const [lastOps, setLastOps] = useState<Record<number, LastOp>>({});

  const noteLastOp = (id: number, op: LastOp) => {
    setLastOps((prev) => ({ ...prev, [id]: op }));
  };

  const toggleAction = useKeyedAsyncAction(
    (id: number, mcp: McpOut, enabled: boolean) =>
      updateMcp.mutateAsync({
        id,
        body: {
          name: mcp.name,
          description: mcp.description,
          catalog_key: mcp.catalog_key ?? "",
          workspace_id: workspaceId,
          enabled,
        },
      }),
    (_result, _id, mcp, enabled) => ({
      message: `${mcp.name} ${enabled ? "enabled" : "disabled"}`,
    }),
    "Failed to update MCP",
  );

  const preflightAction = useKeyedAsyncAction(
    async (id: number, _mcp: McpOut) => {
      const res = await preflightMcp.mutateAsync(id);
      noteLastOp(id, {
        kind: "preflight",
        ok: res.ok,
        at: Date.now(),
        summary: res.ok
          ? "Preflight passed"
          : `Preflight failed${res.diagnostic?.code ? ` (${res.diagnostic.code})` : ""}`,
        detail: res.diagnostic?.message,
      });
      return res;
    },
    (res, _id, mcp) =>
      res.ok
        ? {
            message: `${mcp.name}: preflight OK`,
            description: res.diagnostic?.message,
          }
        : {
            message: `${mcp.name}: preflight failed`,
            description: res.diagnostic?.message,
            variant: "error" as const,
          },
    "Preflight failed",
  );

  const testAction = useKeyedAsyncAction(
    async (id: number, _mcp: McpOut) => {
      const res = await testMcp.mutateAsync(id);
      noteLastOp(id, {
        kind: "test",
        ok: res.ok,
        at: Date.now(),
        summary: res.ok
          ? `Test passed (${res.tools.length} tool${res.tools.length === 1 ? "" : "s"})`
          : `Test failed${res.diagnostic?.code ? ` (${res.diagnostic.code})` : ""}`,
        detail: res.diagnostic?.message,
        tools: res.tools,
      });
      return res;
    },
    (res, _id, mcp) =>
      res.ok
        ? {
            message: `${mcp.name}: connection OK`,
            description: toolNamesSummary(res.tools),
          }
        : {
            message: `${mcp.name}: test failed`,
            description: res.diagnostic?.message,
            variant: "error" as const,
          },
    "Test failed",
  );

  const pullAction = useKeyedAsyncAction(
    async (id: number, _mcp: McpOut) => {
      const res = await pullMcpImage.mutateAsync(id);
      noteLastOp(id, {
        kind: "pull",
        ok: true,
        at: Date.now(),
        summary: `Image pulled: ${res.image}`,
      });
      return res;
    },
    (res, _id, mcp) => ({
      message: `${mcp.name}: image pulled`,
      description: res.image,
    }),
    "Pull failed",
  );

  const reconnectAction = useKeyedAsyncAction(
    async (id: number, _mcp: McpOut) => {
      const res = await reconnectMcp.mutateAsync(id);
      noteLastOp(id, {
        kind: "reconnect",
        ok: res.status === "connected" || res.status === "connecting",
        at: Date.now(),
        summary: `Reconnect requested (status: ${res.status})`,
      });
      return res;
    },
    (res, _id, mcp) => ({
      message: `${mcp.name}: reconnect requested`,
      description: `Status: ${res.status}`,
    }),
    "Reconnect failed",
  );

  const deleteAction = useKeyedAsyncAction(
    (id: number) => deleteMcp.mutateAsync(id),
    () => null,
    "Delete failed",
    { rethrow: true },
  );

  const byAction: Record<ActionKey, { isBusy: (id: number) => boolean }> = {
    toggle: toggleAction,
    preflight: preflightAction,
    test: testAction,
    pull: pullAction,
    reconnect: reconnectAction,
    delete: deleteAction,
  };
  const isBusy = (id: number, action: ActionKey) => byAction[action].isBusy(id);
  const isRowBusy = (id: number) =>
    (Object.keys(byAction) as ActionKey[]).some((action) => byAction[action].isBusy(id));

  const applyEnabled = async (mcp: McpOut, enabled: boolean) => {
    if (!canManage) return;
    await toggleAction.run(mcp.id, mcp, enabled);
  };

  const onToggleEnabled = (mcp: McpOut, enabled: boolean) => {
    if (!canManage) return;
    if (
      !enabled &&
      mcp.enabled &&
      (isConnected(mcp) || (mcp.tool_count ?? 0) > 0 || isRetrying(mcp))
    ) {
      setDisableTarget(mcp);
      return;
    }
    void applyEnabled(mcp, enabled);
  };

  const runPreflight = async (mcp: McpOut) => {
    await preflightAction.run(mcp.id, mcp);
  };

  const runTest = async (mcp: McpOut) => {
    await testAction.run(mcp.id, mcp);
  };

  const runPull = async (mcp: McpOut) => {
    await pullAction.run(mcp.id, mcp);
  };

  const runReconnect = async (mcp: McpOut) => {
    await reconnectAction.run(mcp.id, mcp);
  };

  const runDelete = (id: number): Promise<unknown> => deleteAction.run(id);

  return {
    disableTarget,
    setDisableTarget,
    lastOps,
    isBusy,
    isRowBusy,
    applyEnabled,
    onToggleEnabled,
    runPreflight,
    runTest,
    runPull,
    runReconnect,
    runDelete,
  };
}
