import { Badge } from "@ui/ui/Badge";
import { Button } from "@ui/ui/Button";
import { type Column, DataTable } from "@ui/ui/DataTable";
import { Dialog } from "@ui/ui/Dialog";
import { ApiErrorView } from "@ui/ui/ErrorState";
import { RefreshCw } from "lucide-react";
import { useContainerLogs, useMcpEvents } from "../../api/hooks";
import type { McpConnectionEventOut, McpOut } from "../../api/types";
import { countLabel, formatEpochSec } from "../../lib/utils";
import type { LastOp } from "./configured-types";
import { effectiveStatus } from "./mcp-health";

export function LogsDialog({ mcp, onClose }: { mcp: McpOut; onClose: () => void }) {
  const logs = useContainerLogs(mcp.id);
  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
      title={`${mcp.name} container logs`}
      description="Recent stdout/stderr from the MCP container. Available to superadmins only."
      footer={
        <Button
          variant="secondary"
          size="sm"
          onClick={() => {
            void logs.refetch();
          }}
          loading={logs.isFetching}
        >
          <RefreshCw className="h-4 w-4" />
          Refresh
        </Button>
      }
    >
      {logs.isLoading ? (
        <div className="flex items-center gap-2 text-sm text-fg-muted">
          <RefreshCw className="h-4 w-4 animate-spin" />
          Fetching logs…
        </div>
      ) : logs.isError ? (
        <ApiErrorView
          error={logs.error}
          title="Could not load logs"
          onRetry={() => {
            void logs.refetch();
          }}
        />
      ) : (
        <pre className="max-h-96 overflow-auto whitespace-pre-wrap break-words rounded border border-border-default bg-bg-muted p-3 font-mono text-xs leading-relaxed text-fg-muted">
          {logs.data?.logs || "No logs available."}
        </pre>
      )}
    </Dialog>
  );
}

export function McpDiagnosticsPanel({ mcp, lastOp }: { mcp: McpOut; lastOp?: LastOp }) {
  const events = useMcpEvents(mcp.id);
  const envCount = Object.keys(mcp.container.env ?? {}).length + (mcp.redacted_env?.length ?? 0);
  const endpoint =
    mcp.endpoint ??
    (mcp.transport === "http"
      ? `http://<container>:${mcp.container_port ?? mcp.container.http?.container_port ?? "?"}${
          mcp.container.http?.path ?? "/mcp"
        }`
      : null);

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h3 className="text-sm font-semibold text-fg">Diagnostics: {mcp.name}</h3>
          <p className="text-xs text-fg-muted">
            Runtime state, container configuration, recent operations, and connection events.
          </p>
        </div>
        <Button
          variant="secondary"
          size="sm"
          onClick={() => {
            void events.refetch();
          }}
          loading={events.isFetching}
        >
          <RefreshCw className="h-4 w-4" />
          Refresh events
        </Button>
      </div>

      {lastOp ? (
        <div
          className={`rounded border px-3 py-2 text-sm ${
            lastOp.ok
              ? "border-accent-500/30 bg-accent-500/10 text-fg"
              : "border-danger-500/30 bg-danger-500/10 text-fg"
          }`}
        >
          <p className="font-medium">{lastOp.summary}</p>
          <p className="mt-0.5 text-xs text-fg-muted">
            {new Date(lastOp.at).toLocaleString()}
            {lastOp.detail ? ` — ${lastOp.detail}` : ""}
          </p>
        </div>
      ) : null}

      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <DiagnosticItem label="Status" value={effectiveStatus(mcp)} />
        <DiagnosticItem label="Phase" value={mcp.phase ?? "—"} />
        <DiagnosticItem label="Last attempt" value={formatEpochSec(mcp.last_attempt_at)} />
        <DiagnosticItem label="Next retry" value={formatEpochSec(mcp.next_retry_at)} />
      </div>

      <div className="rounded border border-border-default bg-bg-muted/40 px-3 py-3">
        <p className="mb-1 text-xs font-medium uppercase tracking-wide text-fg-muted">
          Container & runtime
        </p>
        <div className="space-y-1">
          <code className="block break-all font-mono text-xs text-fg-muted">
            {mcp.container.image}:{mcp.container.tag ?? "latest"}
            {mcp.container.command?.length ? ` ${mcp.container.command.join(" ")}` : ""}
          </code>
          {endpoint ? (
            <code className="block break-all font-mono text-xs text-fg-muted">{endpoint}</code>
          ) : null}
        </div>
        <div className="mt-2 flex flex-wrap gap-1.5">
          <Badge variant={mcp.enabled ? "success" : "neutral"}>
            {mcp.enabled ? "enabled" : "disabled"}
          </Badge>
          <Badge variant={mcp.persistent ? "warning" : "neutral"}>
            {mcp.persistent ? "persistent" : "ephemeral"}
          </Badge>
          <Badge variant="neutral">{mcp.transport}</Badge>
          {mcp.catalog_key ? <Badge variant="neutral">catalog: {mcp.catalog_key}</Badge> : null}
          <Badge variant="neutral">network: {mcp.container.network ?? "default"}</Badge>
          <Badge variant="neutral">pull: {mcp.container.pull_policy ?? "missing"}</Badge>
          {mcp.container.user ? <Badge variant="neutral">user: {mcp.container.user}</Badge> : null}
          {envCount ? <Badge variant="neutral">{countLabel(envCount, "env var")}</Badge> : null}
          {(mcp.container.mounts ?? []).length ? (
            <Badge variant="neutral">
              {countLabel((mcp.container.mounts ?? []).length, "mount")}
            </Badge>
          ) : null}
          {(mcp.container.volumes ?? []).length ? (
            <Badge variant="neutral">
              {countLabel((mcp.container.volumes ?? []).length, "volume")}
            </Badge>
          ) : null}
          {mcp.tool_count != null ? (
            <Badge variant="neutral">{countLabel(mcp.tool_count, "tool")}</Badge>
          ) : null}
        </div>
      </div>

      {mcp.diagnostic?.message || mcp.error ? (
        <div className="rounded border border-border-default px-3 py-2 text-sm">
          <p className="mb-1 text-xs font-medium uppercase tracking-wide text-fg-muted">
            Latest diagnostic
          </p>
          <p className="text-fg">{mcp.diagnostic?.message || mcp.error}</p>
          {mcp.diagnostic?.code ? (
            <p className="mt-1 font-mono text-xs text-fg-muted">Code: {mcp.diagnostic.code}</p>
          ) : null}
        </div>
      ) : null}

      <div>
        <p className="mb-2 text-xs font-medium uppercase tracking-wide text-fg-muted">
          Recent connection events
        </p>
        <EventsTable
          events={events.data ?? []}
          loading={events.isLoading}
          error={events.error}
          onRetry={() => {
            void events.refetch();
          }}
        />
      </div>
    </div>
  );
}

const eventColumns: Column<McpConnectionEventOut>[] = [
  {
    id: "ts",
    header: "Time",
    cell: (event) => (
      <span className="whitespace-nowrap text-fg-muted">{new Date(event.ts).toLocaleString()}</span>
    ),
  },
  { id: "operation", header: "Operation", cell: (event) => event.operation },
  {
    id: "status",
    header: "Status",
    cell: (event) => (
      <Badge
        variant={
          event.status === "ok" ? "success" : event.status === "error" ? "danger" : "warning"
        }
      >
        {event.status}
      </Badge>
    ),
  },
  {
    id: "code",
    header: "Code",
    cell: (event) => <span className="font-mono text-xs text-fg-muted">{event.code}</span>,
  },
  {
    id: "message",
    header: "Message",
    cell: (event) => <span className="text-fg-muted">{event.message}</span>,
  },
];

function EventsTable({
  events,
  loading,
  error,
  onRetry,
}: {
  events: McpConnectionEventOut[];
  loading: boolean;
  error: unknown;
  onRetry: () => void;
}) {
  if (loading) {
    return <p className="py-3 text-sm text-fg-muted">Loading events…</p>;
  }
  if (error) {
    return <ApiErrorView error={error} title="Could not load events" onRetry={onRetry} />;
  }
  if (!events.length) {
    return <p className="py-3 text-sm text-fg-muted">No diagnostic events recorded yet.</p>;
  }
  return (
    <div className="overflow-x-auto rounded border border-border-default">
      <DataTable
        data={events}
        columns={eventColumns}
        keyExtractor={(event) => event.id}
        caption="Recent MCP connection events"
      />
    </div>
  );
}

function DiagnosticItem({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded border border-border-default px-3 py-2">
      <p className="text-xs font-medium uppercase tracking-wide text-fg-muted">{label}</p>
      <p className="mt-1 break-words text-sm text-fg">{value}</p>
    </div>
  );
}
