import { cn } from "@ui/lib/cn";
import { type FormattedApiError, formatApiError as formatSharedApiError } from "@ui/ui/ErrorState";
import { ApiError } from "../api/client";

export type { FormattedApiError };
export { cn };

export function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return "-";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "-";
  return d.toLocaleString();
}

export function formatTime(iso: string | null | undefined): string {
  if (!iso) return "-";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "-";
  return d.toLocaleTimeString();
}

export function formatEpochSec(epoch: number | null | undefined): string {
  if (epoch == null || epoch <= 0) return "-";
  return formatDateTime(new Date(epoch * 1000).toISOString());
}

export function truncate(value: string, max = 40): string {
  if (value.length <= max) return value;
  return `${value.slice(0, max)}...`;
}

/** Count label with a real plural instead of the old "N item(s)" copy. */
export function countLabel(count: number, singular: string, plural?: string): string {
  return `${count} ${count === 1 ? singular : (plural ?? `${singular}s`)}`;
}

/** Resolve an API-provided URL against the current origin when it is relative. */
export function absoluteUrl(value: string | null | undefined): string {
  if (!value) return "";
  try {
    return new URL(value, window.location.origin).toString();
  } catch {
    return value;
  }
}

export function errorDetail(err: unknown): string {
  if (err instanceof Error && "detail" in err) {
    const detail = (err as { detail: unknown }).detail;
    if (typeof detail === "string") return detail;
  }
  if (err instanceof Error) return err.message;
  return String(err);
}

const TECHNICAL_DETAIL =
  /network_error|timeout_error|http_\d{3}|traceback|valueerror|validationerror|pydantic|^\s*raise\s|mcpk_|eyJ/i;

/** Map API failures to an actionable primary message plus optional detail. */
export function formatApiError(err: unknown): FormattedApiError {
  const status = err instanceof ApiError ? err.status : 0;
  if (status === 0) {
    // Gateway-specific network fallback: the shared formatter keeps the raw
    // message for generic errors, which is not actionable on these screens.
    const raw = errorDetail(err);
    const timedOut = err instanceof ApiError && err.detail === "timeout_error";
    const message = timedOut
      ? "Request timed out. Try again."
      : "Network unavailable. Check your connection and try again.";
    return {
      message,
      detail: TECHNICAL_DETAIL.test(raw) || raw === message ? undefined : raw.slice(0, 400),
    };
  }
  return formatSharedApiError(err);
}

export function isConflict(err: unknown): boolean {
  return err instanceof ApiError && err.status === 409;
}

export function isNotFound(err: unknown): boolean {
  return err instanceof ApiError && err.status === 404;
}

export function parseCommand(s: string): string[] {
  const out: string[] = [];
  const re = /"([^"]*)"|'([^']*)'|(\S+)/g;
  let m: RegExpExecArray | null;
  while (true) {
    m = re.exec(s);
    if (!m) break;
    out.push(m[1] ?? m[2] ?? m[3]);
  }
  return out;
}

export function joinCommand(args: string[]): string {
  return args
    .map((a) =>
      a.includes(" ") || a.includes('"') || a.includes("'") ? `"${a.replace(/"/g, '\\"')}"` : a,
    )
    .join(" ");
}

export function truncateMiddle(value: string, head = 6, tail = 4): string {
  if (value.length <= head + tail + 1) return value;
  return `${value.slice(0, head)}…${value.slice(-tail)}`;
}

export function formatRelative(epochSeconds: number | null | undefined, now = Date.now()): string {
  if (epochSeconds == null) return "-";
  const diffMs = now - epochSeconds * 1000;
  const past = diffMs >= 0;
  const absMs = Math.abs(diffMs);
  const sec = Math.round(absMs / 1000);
  if (sec < 5) return past ? "just now" : "in a moment";
  if (sec < 60) return past ? `${sec} sec ago` : `in ${sec} sec`;
  const min = Math.round(sec / 60);
  if (min < 60) return past ? `${min} min ago` : `in ${min} min`;
  const hr = Math.round(min / 60);
  if (hr < 24)
    return past ? `${hr} hour${hr === 1 ? "" : "s"} ago` : `in ${hr} hour${hr === 1 ? "" : "s"}`;
  const day = Math.round(hr / 24);
  if (day === 1) return past ? "yesterday" : "tomorrow";
  if (day < 7) return past ? `${day} days ago` : `in ${day} days`;
  const date = new Date(epochSeconds * 1000);
  const month = date.toLocaleString(undefined, { month: "short" });
  if (past && day < 365) return `${month} ${date.getDate()}`;
  return `${month} ${date.getDate()}, ${date.getFullYear()}`;
}

export const AUDIT_ACTIONS: { code: string; label: string }[] = [
  { code: "admin_login", label: "Admin login" },
  { code: "admin_login_failed", label: "Admin login failed" },
  { code: "admin_logout", label: "Admin logout" },
  { code: "admin_bootstrapped", label: "System initialized" },
  { code: "agent_created", label: "Agent created" },
  { code: "agent_updated", label: "Agent updated" },
  { code: "agent_deleted", label: "Agent deleted" },
  { code: "agent_key_rotated", label: "Agent key rotated" },
  { code: "policy_created", label: "Policy created" },
  { code: "policy_updated", label: "Policy updated" },
  { code: "policy_permissions_updated", label: "Policy permissions updated" },
  { code: "policy_deleted", label: "Policy deleted" },
  { code: "mcp_created", label: "MCP added" },
  { code: "mcp_updated", label: "MCP updated" },
  { code: "mcp_deleted", label: "MCP removed" },
  { code: "mcp_connected", label: "MCP connected" },
  { code: "mcp_failed", label: "MCP failed" },
  { code: "mcp_preflight", label: "MCP preflight" },
  { code: "mcp_reconnected", label: "MCP reconnected" },
  { code: "mcp_tested", label: "MCP tested" },
  { code: "tool_call", label: "Tool called" },
  { code: "tool_call_denied", label: "Tool denied" },
  { code: "tool_call_unavailable", label: "Tool unavailable" },
  { code: "cache_flushed", label: "Cache flushed" },
];

export const AUDIT_STATUS_LABELS: Record<
  string,
  { label: string; tone: "success" | "danger" | "warning" | "neutral" }
> = {
  ok: { label: "ok", tone: "success" },
  denied: { label: "denied", tone: "danger" },
  error: { label: "error", tone: "danger" },
  invalid: { label: "invalid", tone: "warning" },
};

export const AUDIT_REASON_LABELS: Record<string, string> = {
  unknown_tool: "tool not found",
  no_permission: "no permission",
  mcp_unavailable: "MCP not connected",
  unauthenticated: "unauthenticated",
  quota_exceeded: "quota exceeded",
  invalid_credentials: "invalid credentials",
  exception: "spawn exception",
};
