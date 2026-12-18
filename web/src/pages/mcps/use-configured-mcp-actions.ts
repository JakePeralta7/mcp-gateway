import { useState } from "react";
import { toast } from "sonner";
import {
  useDeleteMcp,
  usePreflightMcp,
  usePullMcpImage,
  useReconnectMcp,
  useTestMcp,
  useUpdateMcp,
} from "../../api/hooks";
import type { McpOut } from "../../api/types";
import { errorDetail } from "../../lib/utils";
import type { ActionKey, LastOp } from "./configured-types";
import { isConnected, isRetrying } from "./mcp-health";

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

  const [busy, setBusy] = useState<Record<string, boolean>>({});
  const [lastOps, setLastOps] = useState<Record<number, LastOp>>({});

  const setBusyFlag = (id: number, action: ActionKey, value: boolean) => {
    const key = `${id}:${action}`;
    setBusy((prev) => {
      if (value) return { ...prev, [key]: true };
      const next = { ...prev };
      delete next[key];
      return next;
    });
  };
  const isBusy = (id: number, action: ActionKey) => Boolean(busy[`${id}:${action}`]);
  const isRowBusy = (id: number) => Object.keys(busy).some((k) => k.startsWith(`${id}:`));

  const noteLastOp = (id: number, op: LastOp) => {
    setLastOps((prev) => ({ ...prev, [id]: op }));
  };

  const applyEnabled = async (mcp: McpOut, enabled: boolean) => {
    if (!canManage) return;
    setBusyFlag(mcp.id, "toggle", true);
    try {
      await updateMcp.mutateAsync({
        id: mcp.id,
        body: {
          name: mcp.name,
          description: mcp.description,
          catalog_key: mcp.catalog_key ?? "",
          workspace_id: workspaceId,
          enabled,
        },
      });
      toast.success(`${mcp.name} ${enabled ? "enabled" : "disabled"}`);
    } catch (err) {
      toast.error("Failed to update MCP", { description: errorDetail(err) });
    } finally {
      setBusyFlag(mcp.id, "toggle", false);
    }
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
    setBusyFlag(mcp.id, "preflight", true);
    try {
      const res = await preflightMcp.mutateAsync(mcp.id);
      const detail = res.diagnostic?.message;
      noteLastOp(mcp.id, {
        kind: "preflight",
        ok: res.ok,
        at: Date.now(),
        summary: res.ok
          ? "Preflight passed"
          : `Preflight failed${res.diagnostic?.code ? ` (${res.diagnostic.code})` : ""}`,
        detail,
      });
      if (res.ok) {
        toast.success(`${mcp.name}: preflight OK`, { description: detail });
      } else {
        toast.error(`${mcp.name}: preflight failed`, { description: detail });
      }
    } catch (err) {
      toast.error("Preflight failed", { description: errorDetail(err) });
    } finally {
      setBusyFlag(mcp.id, "preflight", false);
    }
  };

  const runTest = async (mcp: McpOut) => {
    setBusyFlag(mcp.id, "test", true);
    try {
      const res = await testMcp.mutateAsync(mcp.id);
      const detail = res.diagnostic?.message;
      noteLastOp(mcp.id, {
        kind: "test",
        ok: res.ok,
        at: Date.now(),
        summary: res.ok
          ? `Test passed (${res.tools.length} tool${res.tools.length === 1 ? "" : "s"})`
          : `Test failed${res.diagnostic?.code ? ` (${res.diagnostic.code})` : ""}`,
        detail,
      });
      if (res.ok) {
        toast.success(`${mcp.name}: connection OK`, {
          description: `${res.tools.length} tools available`,
        });
      } else {
        toast.error(`${mcp.name}: test failed`, { description: detail });
      }
    } catch (err) {
      toast.error("Test failed", { description: errorDetail(err) });
    } finally {
      setBusyFlag(mcp.id, "test", false);
    }
  };

  const runPull = async (mcp: McpOut) => {
    setBusyFlag(mcp.id, "pull", true);
    try {
      const res = await pullMcpImage.mutateAsync(mcp.id);
      noteLastOp(mcp.id, {
        kind: "pull",
        ok: true,
        at: Date.now(),
        summary: `Image pulled: ${res.image}`,
      });
      toast.success(`${mcp.name}: image pulled`, { description: res.image });
    } catch (err) {
      toast.error("Pull failed", { description: errorDetail(err) });
    } finally {
      setBusyFlag(mcp.id, "pull", false);
    }
  };

  const runReconnect = async (mcp: McpOut) => {
    setBusyFlag(mcp.id, "reconnect", true);
    try {
      const res = await reconnectMcp.mutateAsync(mcp.id);
      noteLastOp(mcp.id, {
        kind: "reconnect",
        ok: res.status === "connected" || res.status === "connecting",
        at: Date.now(),
        summary: `Reconnect requested (status: ${res.status})`,
      });
      toast.success(`${mcp.name}: reconnect requested`, { description: `Status: ${res.status}` });
    } catch (err) {
      toast.error("Reconnect failed", { description: errorDetail(err) });
    } finally {
      setBusyFlag(mcp.id, "reconnect", false);
    }
  };

  const runDelete = async (id: number) => {
    setBusyFlag(id, "delete", true);
    try {
      return await deleteMcp.mutateAsync(id);
    } finally {
      setBusyFlag(id, "delete", false);
    }
  };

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
