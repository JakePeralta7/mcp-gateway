import type { McpOut } from "../../api/types";
import { formatRelative } from "../../lib/format";

export function isConnected(mcp: McpOut): boolean {
  return mcp.status === "connected";
}

export function needsAttention(mcp: McpOut): boolean {
  if (!mcp.enabled) return false;
  const s = (mcp.status ?? "").toLowerCase();
  const p = (mcp.phase ?? "").toLowerCase();
  return (
    s === "error" ||
    s === "disconnected" ||
    s === "failed" ||
    p === "error" ||
    p === "failed" ||
    Boolean(mcp.error) ||
    Boolean(mcp.diagnostic?.message && s !== "connected")
  );
}

export function isRetrying(mcp: McpOut): boolean {
  if (!mcp.enabled || isConnected(mcp)) return false;
  if (mcp.next_retry_at && mcp.next_retry_at * 1000 > Date.now()) return true;
  const p = (mcp.phase ?? "").toLowerCase();
  const s = (mcp.status ?? "").toLowerCase();
  return (
    p === "connecting" ||
    p === "reconnecting" ||
    p.includes("retry") ||
    p.includes("backoff") ||
    s === "connecting" ||
    s === "registered"
  );
}

export function effectiveStatus(mcp: McpOut): string {
  if (!mcp.enabled) return "disabled";
  return mcp.status ?? "unknown";
}

const PHASE_HELP: Record<string, string> = {
  preflight: "Checking runtime prerequisites before launch.",
  image_pull: "Pulling the MCP container image.",
  run: "Starting the MCP container.",
  initialize: "Opening the MCP protocol session.",
  list_tools: "Discovering the tools this MCP exposes.",
  connected: "Connected and serving tools.",
  disconnected: "Stopped or lost its connection; check events and logs.",
  registered: "Registered with the gateway but not connected yet.",
  disabled: "Disabled by an administrator; this MCP is not exposed to agents.",
};

/** Plain-language explanation of a lifecycle phase value. */
export function phaseHelp(phase: string | null | undefined): string {
  if (!phase) return "No lifecycle phase reported yet.";
  return PHASE_HELP[phase.toLowerCase()] ?? `Lifecycle phase reported by the gateway: ${phase}.`;
}

export function attentionRank(mcp: McpOut): number {
  if (needsAttention(mcp)) return 0;
  if (isRetrying(mcp)) return 1;
  if (!mcp.enabled) return 3;
  if (isConnected(mcp)) return 4;
  return 2;
}

export function healthSummary(
  mcp: McpOut,
): { text: string; tone: "danger" | "warn" | "muted" } | null {
  const msg = mcp.diagnostic?.message || mcp.error || null;
  if (needsAttention(mcp)) {
    return {
      text: msg ?? "Needs attention. Open details for diagnostics and logs.",
      tone: "danger",
    };
  }
  if (isRetrying(mcp)) {
    if (mcp.next_retry_at) {
      return {
        text: `Retry ${formatRelative(mcp.next_retry_at)}${msg ? ` · ${msg}` : ""}`,
        tone: "warn",
      };
    }
    return { text: msg ?? "Connecting or waiting to retry.", tone: "warn" };
  }
  if (!mcp.enabled) {
    return { text: "Disabled — not exposed to agents.", tone: "muted" };
  }
  if (msg && isConnected(mcp)) {
    return { text: msg, tone: "muted" };
  }
  return null;
}
