import { Alert } from "@ui/ui/Alert";
import type { SpoolPendingMeta } from "../../api/types";
import { countLabel } from "../../lib/utils";

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KiB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MiB`;
}

function formatAge(seconds: number): string {
  const total = Math.max(0, Math.round(seconds));
  if (total < 60) return `${total}s`;
  const minutes = Math.floor(total / 60);
  if (minutes < 60) return `${minutes}m ${total % 60}s`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours}h ${minutes % 60}m`;
  return `${Math.floor(hours / 24)}d ${hours % 24}h`;
}

/**
 * Additive spool backlog metadata on audit list/query responses: events are
 * buffered on this replica and are not visible in the results until replayed.
 * Absent metadata (healthy spool) renders nothing; a 503 remains the error
 * state owned by the results table.
 */
export function SpoolPendingBanner({ spool }: { spool?: SpoolPendingMeta | null }) {
  if (!spool) return null;
  return (
    <Alert variant="warn" role="status" className="flex flex-col gap-1">
      <p className="font-medium text-fg">Some audit events are waiting to be written</p>
      <p className="text-fg-muted">
        {countLabel(spool.pending_events, "event")} ({formatBytes(spool.pending_bytes)}) are
        buffered in the audit spool; the oldest is {formatAge(spool.oldest_age_seconds)} old. They
        are not included in these results until replayed.
      </p>
      <a
        href="/docs/operations/observability"
        className="text-sm font-medium text-accent-600 underline underline-offset-2"
      >
        Audit spool and alerting docs
      </a>
    </Alert>
  );
}
