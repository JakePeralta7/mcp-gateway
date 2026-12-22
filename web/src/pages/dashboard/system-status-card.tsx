import { Link } from "@tanstack/react-router";
import { Badge } from "@ui/ui/Badge";
import { Button } from "@ui/ui/Button";
import { Card, CardBody, CardHeader } from "@ui/ui/Card";
import { Skeleton } from "@ui/ui/Skeleton";
import { useAuthRole, useHealth, useReadyz } from "../../api/hooks";
import type { ReadinessLeg, ReadyzOut, SpoolPendingMeta } from "../../api/types";

/**
 * Compact gateway status: the /readyz legs every operator needs, the
 * admin-only MCP manager state from /api/health, and audit spool backlog when
 * the audit response carries it. Both queries poll every 30s and pause while
 * the tab is hidden (refetchIntervalInBackground stays false), so an idle
 * dashboard does not hammer the probes.
 */

const LEG_LABELS: Record<keyof ReadyzOut["checks"], string> = {
  database: "Database",
  manager: "MCP manager",
  audit: "Audit writer",
};

const REASON_COPY: Record<string, string> = {
  database_unavailable: "The database is unavailable.",
  manager_not_started: "The MCP manager has not started.",
  audit_unavailable: "The audit writer is degraded (ClickHouse unavailable).",
};

function legBadge(leg: ReadinessLeg) {
  if (leg === "ok") return <Badge variant="success">OK</Badge>;
  if (leg === "unavailable") return <Badge variant="danger">Unavailable</Badge>;
  return <Badge variant="neutral">Not configured</Badge>;
}

function formatAge(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds <= 0) return "0s";
  if (seconds < 60) return `${Math.round(seconds)}s`;
  if (seconds < 3600) return `${Math.round(seconds / 60)}m`;
  return `${Math.round(seconds / 3600)}h`;
}

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KiB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MiB`;
}

function SkeletonLines({ label }: { label: string }) {
  return (
    <div role="status" aria-busy="true" aria-label={label}>
      <span className="sr-only">{label}…</span>
      <Skeleton variant="text" lines={2} />
    </div>
  );
}

export function SystemStatusCard({ spoolPending }: { spoolPending?: SpoolPendingMeta | null }) {
  const { isAdmin } = useAuthRole();
  const readyz = useReadyz();
  const health = useHealth(30_000, isAdmin);

  const data: ReadyzOut | undefined = readyz.data;
  const ready = data?.status === "ready";
  const mcpRows = health.data?.mcps ?? [];
  const connected = mcpRows.filter((mcp) => mcp.status === "connected").length;
  const problems = mcpRows.filter((mcp) => mcp.status !== "connected");
  const checkedAt = readyz.dataUpdatedAt
    ? new Date(readyz.dataUpdatedAt).toLocaleTimeString()
    : null;

  return (
    <Card>
      <CardHeader
        title="System status"
        description="Live gateway readiness and runtime state."
        actions={
          <div className="flex items-center gap-2">
            <Button
              variant="ghost"
              size="xs"
              aria-label="Refresh system status"
              onClick={() => {
                void readyz.refetch();
                if (isAdmin) void health.refetch();
              }}
            >
              Refresh
            </Button>
            <a
              href="/metrics"
              target="_blank"
              rel="noreferrer"
              className="text-sm font-medium text-accent-600 hover:underline"
            >
              Metrics
            </a>
          </div>
        }
      />
      <CardBody className="flex flex-col gap-3 pt-4">
        {readyz.isLoading ? (
          <SkeletonLines label="Loading system status" />
        ) : readyz.isError ? (
          <div
            role="alert"
            className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-danger-500/40 bg-danger-500/10 p-3 text-sm text-danger-700"
          >
            <span>Could not reach the gateway readiness probe.</span>
            <Button variant="ghost" size="xs" onClick={() => void readyz.refetch()}>
              Retry
            </Button>
          </div>
        ) : data ? (
          <>
            <div className="flex flex-wrap items-center gap-2">
              <Badge variant={ready ? "success" : "warning"} dot>
                {ready ? "Ready" : "Degraded"}
              </Badge>
              {!ready && data.reason ? (
                <span className="text-xs text-fg-muted">
                  {REASON_COPY[data.reason] ?? data.reason}
                </span>
              ) : null}
              {readyz.isFetching ? (
                <span className="text-xs text-fg-faint" aria-live="polite">
                  Refreshing…
                </span>
              ) : null}
              {checkedAt ? (
                <span className="ml-auto text-xs text-fg-faint">Checked {checkedAt}</span>
              ) : null}
            </div>
            <dl className="grid grid-cols-1 gap-2 sm:grid-cols-3">
              {(Object.keys(LEG_LABELS) as Array<keyof ReadyzOut["checks"]>).map((leg) => (
                <div
                  key={leg}
                  className="flex items-center justify-between gap-2 rounded-md border border-border-default bg-bg-muted px-3 py-2"
                >
                  <dt className="text-xs text-fg-muted">{LEG_LABELS[leg]}</dt>
                  <dd>{legBadge(data.checks[leg])}</dd>
                </div>
              ))}
            </dl>
          </>
        ) : null}

        {isAdmin ? (
          <div className="flex flex-col gap-1 border-t border-border-default pt-3">
            {health.isLoading ? (
              <SkeletonLines label="Loading MCP runtime" />
            ) : health.isError ? (
              <div className="flex flex-wrap items-center justify-between gap-2 text-sm text-fg-muted">
                <span>Could not load MCP runtime state.</span>
                <Button variant="ghost" size="xs" onClick={() => void health.refetch()}>
                  Retry
                </Button>
              </div>
            ) : (
              <>
                <p className="text-sm text-fg-muted">
                  MCP runtime:{" "}
                  <span className="font-medium text-fg">
                    {connected} of {mcpRows.length}
                  </span>{" "}
                  connected
                </p>
                {problems.length > 0 ? (
                  <p className="text-xs text-fg-muted">
                    {problems
                      .slice(0, 4)
                      .map((mcp) => `${mcp.name} (${mcp.status})`)
                      .join(", ")}
                    {problems.length > 4 ? ` +${problems.length - 4} more` : ""}
                  </p>
                ) : null}
              </>
            )}
          </div>
        ) : null}

        {spoolPending ? (
          <div
            className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-warning-500/40 bg-warning-500/10 p-3 text-sm text-warning-700"
            role={spoolPending.pending_events > 0 ? "alert" : "status"}
          >
            <span>
              Audit spool: {spoolPending.pending_events} events (
              {formatBytes(spoolPending.pending_bytes)}) pending, oldest{" "}
              {formatAge(spoolPending.oldest_age_seconds)}.
            </span>
            <Link to="/audit" className="font-medium underline">
              Inspect audit
            </Link>
          </div>
        ) : null}
      </CardBody>
    </Card>
  );
}
