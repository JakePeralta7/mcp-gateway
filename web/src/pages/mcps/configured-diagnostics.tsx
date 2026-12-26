import { Badge } from "@ui/ui/Badge";
import { Button } from "@ui/ui/Button";
import { type Column, DataTable } from "@ui/ui/DataTable";
import { Dialog } from "@ui/ui/Dialog";
import { ApiErrorView } from "@ui/ui/ErrorState";
import { Select } from "@ui/ui/FormField";
import { Download, RefreshCw } from "lucide-react";
import { type ReactNode, useState } from "react";
import { useAuthRole, useContainerLogs, useMcpEvents } from "../../api/hooks";
import type { McpConnectionEventOut, McpOut } from "../../api/types";
import { McpToolsDialog } from "../../components/mcp/mcp-tools-dialog";
import { countLabel, formatEpochSec } from "../../lib/format";
import type { LastOp } from "./configured-types";
import { effectiveStatus, phaseHelp } from "./mcp-health";

const LOG_TAIL_OPTIONS = [200, 1000, 5000] as const;
type LogTail = (typeof LOG_TAIL_OPTIONS)[number];

export function LogsDialog({ mcp, onClose }: { mcp: McpOut; onClose: () => void }) {
  const [tail, setTail] = useState<LogTail>(200);
  const logs = useContainerLogs(mcp.id, tail);
  const logText = logs.data?.logs ?? "";

  const downloadLogs = () => {
    const blob = new Blob([logText], { type: "text/plain;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = `${mcp.name.replace(/[^a-z0-9._-]+/gi, "-")}-container-logs-${tail}.txt`;
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
    // Revoke after the click's default action has been queued: revoking in the
    // same tick can cancel the download in some browsers.
    setTimeout(() => URL.revokeObjectURL(url), 0);
  };

  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
      title={`${mcp.name} container logs`}
      description="Recent stdout/stderr from the MCP container. Available to superadmins only."
      footer={
        <>
          <Button
            variant="secondary"
            size="sm"
            onClick={downloadLogs}
            disabled={!logText}
            title="Download the loaded log lines as a text file"
          >
            <Download className="h-4 w-4" />
            Download
          </Button>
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
        </>
      }
    >
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <label className="flex items-center gap-2 text-sm text-fg-muted" htmlFor="mcp-log-tail">
          Lines
          <Select
            id="mcp-log-tail"
            value={String(tail)}
            onChange={(event) => setTail(Number(event.target.value) as LogTail)}
          >
            {LOG_TAIL_OPTIONS.map((option) => (
              <option key={option} value={option}>
                {option}
              </option>
            ))}
          </Select>
        </label>
        <span className="text-xs text-fg-muted">
          Bounded to the runtime&apos;s 1-5000 line window.
        </span>
      </div>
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
          {logText || "No logs available."}
        </pre>
      )}
    </Dialog>
  );
}

export function McpDiagnosticsPanel({
  mcp,
  lastOp,
  actions,
}: {
  mcp: McpOut;
  lastOp?: LastOp;
  /** Optional page-level actions (for example Test connection) shown in the header. */
  actions?: ReactNode;
}) {
  const events = useMcpEvents(mcp.id);
  const { isAdmin } = useAuthRole();
  const [toolsFor, setToolsFor] = useState<McpOut | null>(null);
  const envCount = Object.keys(mcp.container.env ?? {}).length + (mcp.redacted_env?.length ?? 0);
  const endpoint =
    mcp.endpoint ??
    (mcp.transport === "http"
      ? `http://<container>:${mcp.container_port ?? mcp.container.http?.container_port ?? "?"}${
          mcp.container.http?.path ?? "/mcp"
        }`
      : null);
  const connected = effectiveStatus(mcp) === "connected";
  const tools = mcp.tools ?? [];

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h3 className="text-sm font-semibold text-fg">Diagnostics: {mcp.name}</h3>
          <p className="text-xs text-fg-muted">
            Runtime state, container configuration, recent operations, and connection events.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {actions}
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
            {lastOp.detail ? ` - ${lastOp.detail}` : ""}
          </p>
          {lastOp.tools ? (
            <div className="mt-2">
              <p className="mb-1 text-xs font-medium uppercase tracking-wide text-fg-muted">
                Tool names returned by the test
              </p>
              <ToolChipList tools={lastOp.tools} emptyMessage="The test returned no tool names." />
            </div>
          ) : null}
        </div>
      ) : null}

      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <DiagnosticItem label="Status" value={effectiveStatus(mcp)} />
        <DiagnosticItem label="Phase" value={mcp.phase ?? "—"} hint={phaseHelp(mcp.phase)} />
        <DiagnosticItem label="Last seen" value={formatEpochSec(mcp.last_seen)} />
        <DiagnosticItem label="Container status" value={mcp.container_status ?? "—"} />
        <DiagnosticItem label="Last attempt" value={formatEpochSec(mcp.last_attempt_at)} />
        <DiagnosticItem label="Next retry" value={formatEpochSec(mcp.next_retry_at)} />
      </div>

      <div className="rounded border border-border-default bg-bg-muted/40 px-3 py-3">
        <p className="mb-1 text-xs font-medium uppercase tracking-wide text-fg-muted">
          Container &amp; runtime
        </p>
        <div className="space-y-1">
          <code className="block break-all font-mono text-xs text-fg-muted">
            {mcp.container.image}:{mcp.container.tag ?? "latest"}
            {mcp.container.command?.length ? ` ${mcp.container.command.join(" ")}` : ""}
          </code>
          {endpoint ? (
            <code className="block break-all font-mono text-xs text-fg-muted">{endpoint}</code>
          ) : null}
          {mcp.data_path ? (
            <code className="block break-all font-mono text-xs text-fg-muted">
              data volume mounted at {mcp.data_path} inside the container
            </code>
          ) : mcp.persistent ? (
            <code className="block break-all font-mono text-xs text-fg-muted">
              data: persistent volume (mount path not reported)
            </code>
          ) : null}
        </div>
        <div className="mt-2 flex flex-wrap gap-1.5">
          <Badge variant={mcp.enabled ? "success" : "neutral"}>
            {mcp.enabled ? "enabled" : "disabled by admin"}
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

      <div className="rounded border border-border-default px-3 py-3">
        <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
          <p className="text-xs font-medium uppercase tracking-wide text-fg-muted">
            Exposed tools{typeof mcp.tool_count === "number" ? ` (${mcp.tool_count})` : ""}
          </p>
          {isAdmin ? (
            <Button variant="secondary" size="sm" onClick={() => setToolsFor(mcp)}>
              Inspect tools
            </Button>
          ) : null}
        </div>
        <ToolChipList
          tools={tools}
          emptyMessage={
            connected
              ? "Connected, but the MCP reported no tools."
              : "No tools discovered until this MCP is connected."
          }
        />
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

      {toolsFor ? (
        <McpToolsDialog key={toolsFor.id} mcp={toolsFor} onClose={() => setToolsFor(null)} />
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

function ToolChipList({
  tools,
  emptyMessage,
  visibleLimit = 12,
}: {
  tools: string[];
  emptyMessage?: string;
  visibleLimit?: number;
}) {
  const [expanded, setExpanded] = useState(false);
  if (!tools.length) {
    return emptyMessage ? <p className="text-sm text-fg-muted">{emptyMessage}</p> : null;
  }
  const shown = expanded ? tools : tools.slice(0, visibleLimit);
  return (
    <div className="flex flex-wrap items-center gap-1.5">
      {shown.map((tool) => (
        <code
          key={tool}
          className="max-w-full break-all rounded bg-bg-muted px-1.5 py-0.5 font-mono text-xs text-fg-muted"
        >
          {tool}
        </code>
      ))}
      {tools.length > visibleLimit ? (
        <Button variant="ghost" size="sm" onClick={() => setExpanded((value) => !value)}>
          {expanded ? "Show fewer" : `Show all ${tools.length}`}
        </Button>
      ) : null}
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
    id: "phase",
    header: "Phase",
    cell: (event) => (
      <span title={phaseHelp(event.phase)} className="text-fg-muted">
        {event.phase}
      </span>
    ),
  },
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
    id: "duration",
    header: "Duration",
    cell: (event) =>
      event.duration_ms != null ? (
        <span className="whitespace-nowrap text-fg-muted">{event.duration_ms} ms</span>
      ) : (
        <span className="text-fg-faint">—</span>
      ),
  },
  {
    id: "tools",
    header: "Tools",
    cell: (event) =>
      event.tool_count != null ? (
        <span className="text-fg-muted">{event.tool_count}</span>
      ) : (
        <span className="text-fg-faint">—</span>
      ),
  },
  {
    id: "retry",
    header: "Retry",
    cell: (event) =>
      event.retry_at ? (
        <span className="whitespace-nowrap text-fg-muted">
          {new Date(event.retry_at).toLocaleString()}
        </span>
      ) : (
        <span className="text-fg-faint">—</span>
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

function DiagnosticItem({ label, value, hint }: { label: string; value: string; hint?: string }) {
  return (
    <div className="rounded border border-border-default px-3 py-2">
      <p className="text-xs font-medium uppercase tracking-wide text-fg-muted">{label}</p>
      <p className="mt-1 break-words text-sm text-fg">{value}</p>
      {hint ? <p className="mt-0.5 text-xs text-fg-muted">{hint}</p> : null}
    </div>
  );
}
