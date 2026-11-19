import {
  Activity,
  ChevronDown,
  ChevronUp,
  Container,
  Download,
  Pencil,
  Play,
  RefreshCw,
  Trash2,
} from "lucide-react";
import { Icon } from "../../components/ui/icon";
import { getMcpIcon } from "../../lib/mcp-icons";
import { useState } from "react";
import {
  useContainerLogs,
  useDeleteMcp,
  useMcpEvents,
  useMcps,
  usePreflightMcp,
  usePullMcpImage,
  useReconnectMcp,
  useTestMcp,
  useUpdateMcp,
  useWorkspaceRole,
} from "../../api/hooks";
import type { McpOut } from "../../api/types";
import { StatusBadge } from "../../components/ui/status-badge";
import { Badge } from "../../components/ui/badge";
import { Button } from "../../components/ui/button";
import { Card, CardBody, CardHeader } from "../../components/ui/card";
import { Dialog } from "../../components/ui/dialog";
import { EmptyState } from "../../components/ui/empty-state";
import { DeleteDialog, ResourceCard } from "../../components/ui/resource";
import { Switch } from "../../components/ui/switch";
import { type Column } from "../../components/ui/table";
import { useToast } from "../../components/ui/toast";
import { errorDetail, formatEpochSec } from "../../lib/utils";
import { useWorkspace } from "../../contexts/workspace-context";
import { McpFormDialog } from "./mcp-form-dialog";

export function ConfiguredPage() {
  const { toast } = useToast();
  const { workspace } = useWorkspace();
  const { isAdmin } = useWorkspaceRole(workspace?.id);
  const mcps = useMcps(workspace?.id ?? 0);
  const updateMcp = useUpdateMcp();
  const deleteMcp = useDeleteMcp();
  const preflightMcp = usePreflightMcp();
  const testMcp = useTestMcp();
  const reconnectMcp = useReconnectMcp();
  const pullMcpImage = usePullMcpImage();

  const [createOpen, setCreateOpen] = useState(false);
  const [editing, setEditing] = useState<McpOut | null>(null);
  const [deleting, setDeleting] = useState<McpOut | null>(null);
  const [testing, setTesting] = useState<McpOut | null>(null);
  const [detailsId, setDetailsId] = useState<number | null>(null);
  const [logsFor, setLogsFor] = useState<McpOut | null>(null);

  const selectedDetails = (mcps.data ?? []).find((mcp) => mcp.id === detailsId) ?? null;
  const events = useMcpEvents(detailsId);
  const logs = useContainerLogs(logsFor?.id ?? null);

  const onToggleEnabled = async (mcp: McpOut, enabled: boolean) => {
    try {
      await updateMcp.mutateAsync({
        id: mcp.id,
        body: {
          name: mcp.name,
          description: mcp.description,
          catalog_key: mcp.catalog_key ?? "",
          workspace_id: workspace?.id ?? 0,
          enabled,
        },
      });
      toast("success", `${mcp.name} ${enabled ? "enabled" : "disabled"}`);
    } catch (err) {
      toast("error", "Failed to update MCP", errorDetail(err));
    }
  };

  const columns: Column<McpOut>[] = [
    {
      key: "name",
      header: "Name",
      render: (p) => (
        <div className="flex min-w-0 items-center gap-2.5">
          <Icon name={getMcpIcon(p.catalog_key ?? p.name)} category="mcp" size={20} className="shrink-0" />
          <div className="min-w-0">
            <p className="font-medium text-fg">{p.name}</p>
            {p.description ? <p className="truncate text-xs text-fg-muted">{p.description}</p> : null}
            {p.diagnostic?.code ? (
              <p className="mt-1 truncate font-mono text-xs text-fg-muted">{p.diagnostic.code}</p>
            ) : null}
          </div>
        </div>
      ),
    },
    {
      key: "status",
      header: "Status",
      render: (p) => <StatusBadge status={p.status} />,
    },
    {
      key: "phase",
      header: "Phase",
      render: (p) => <span className="text-fg-muted">{p.phase ?? "-"}</span>,
    },
    {
      key: "tools",
      header: "Tools",
      render: (p) => <span className="text-fg-muted">{p.tool_count ?? 0}</span>,
    },
    {
      key: "last_seen",
      header: "Last seen",
      render: (p) => <span className="text-fg-muted">{formatEpochSec(p.last_seen)}</span>,
    },
    {
      key: "enabled",
      header: "Enabled",
      render: (p) => (
        <Switch
          checked={p.enabled}
          onCheckedChange={(v) => onToggleEnabled(p, v)}
          disabled={!isAdmin}
        />
      ),
    },
    {
      key: "actions",
      header: "Actions",
      className: "text-right",
      render: (p) => (
        <div className="flex items-center justify-end gap-1">
          {isAdmin ? (
            <>
              <Button
                variant="ghost"
                size="icon"
                title="Preflight"
                onClick={() =>
                  preflightMcp
                    .mutateAsync(p.id)
                    .then((res) => {
                      toast(
                        res.ok ? "success" : "error",
                        `${p.name} preflight ${res.ok ? "OK" : "failed"}`,
                        res.diagnostic.message,
                      );
                    })
                    .catch((err) => toast("error", "Preflight failed", errorDetail(err)))
                }
              >
                <Activity className="h-4 w-4" />
              </Button>
              <Button
                variant="ghost"
                size="icon"
                title="Test connection"
                onClick={() => {
                  setTesting(p);
                  testMcp
                    .mutateAsync(p.id)
                    .then((res) => {
                      if (res.ok) {
                        toast("success", `${p.name} OK`, `${res.tools.length} tools available`);
                      } else {
                        toast("error", `${p.name} failed`, res.diagnostic.message);
                      }
                    })
                    .catch((err) => toast("error", "Test failed", errorDetail(err)))
                    .finally(() => setTesting(null));
                }}
              >
                <Play className="h-4 w-4" />
              </Button>
              <Button
                variant="ghost"
                size="icon"
                title="Pull image"
                onClick={() =>
                  pullMcpImage
                    .mutateAsync(p.id)
                    .then((res) => toast("success", `${res.image} pulled`))
                    .catch((err) => toast("error", "Pull failed", errorDetail(err)))
                }
              >
                <Download className="h-4 w-4" />
              </Button>
              <Button
                variant="ghost"
                size="icon"
                title="Reconnect"
                onClick={() =>
                  reconnectMcp
                    .mutateAsync(p.id)
                    .then((res) => toast("success", `${p.name} ${res.status}`))
                    .catch((err) => toast("error", "Reconnect failed", errorDetail(err)))
                }
              >
                <RefreshCw className="h-4 w-4" />
              </Button>
              <Button variant="ghost" size="icon" title="Edit" onClick={() => setEditing(p)}>
                <Pencil className="h-4 w-4" />
              </Button>
              <Button variant="ghost" size="icon" title="Delete" onClick={() => setDeleting(p)}>
                <Trash2 className="h-4 w-4 text-danger-500" />
              </Button>
              <Button
                variant="ghost"
                size="icon"
                title="Container logs"
                onClick={() => setLogsFor(p)}
              >
                <Container className="h-4 w-4" />
              </Button>
              <Button
                variant="ghost"
                size="icon"
                title={detailsId === p.id ? "Hide diagnostics" : "Show diagnostics"}
                onClick={() => setDetailsId((id) => (id === p.id ? null : p.id))}
              >
                {detailsId === p.id ? (
                  <ChevronUp className="h-4 w-4" />
                ) : (
                  <ChevronDown className="h-4 w-4" />
                )}
              </Button>
            </>
          ) : null}
        </div>
      ),
    },
  ];

  return (
    <div className="flex flex-col gap-6">
      <ResourceCard
        title="Configured MCPs"
        countLabel={`${mcps.data?.length ?? 0} MCP(s)`}
        columns={columns}
        rows={mcps.data ?? []}
        rowKey={(p) => p.id}
        loading={mcps.isLoading}
        emptyState={
          <EmptyState
            icon={<Icon name="server" category="ui" size={32} />}
            title="No MCPs yet"
            description="Browse the catalog to add your first MCP server."
          />
        }
      />

      {selectedDetails ? <McpDiagnosticsPanel mcp={selectedDetails} events={events} /> : null}

      {editing ? (
        <McpFormDialog
          open={editing !== null}
          onOpenChange={(open) => !open && setEditing(null)}
          mcp={editing}
          onSaved={() => {}}
        />
      ) : null}

      <McpFormDialog
        open={createOpen}
        onOpenChange={(open) => {
          setCreateOpen(open);
        }}
        onSaved={() => {}}
      />

      <DeleteDialog
        target={deleting}
        onClose={() => setDeleting(null)}
        mutation={deleteMcp}
        title={(p) => `Delete ${p.name}?`}
        description={(p) => `The MCP "${p.name}" will be removed. This cannot be undone.`}
        successMessage="MCP deleted"
      />

      {testing ? (
        <Dialog
          open={testing !== null}
          onOpenChange={(open) => !open && setTesting(null)}
          title={`Testing ${testing.name}`}
          description="Launching the server and listing its tools..."
        >
          <div className="flex items-center gap-2 text-sm text-fg-muted">
            <RefreshCw className="h-4 w-4 animate-spin" />
            Please wait
          </div>
        </Dialog>
      ) : null}

      {logsFor ? (
        <Dialog
          open={logsFor !== null}
          onOpenChange={(open) => {
            if (!open) setLogsFor(null);
          }}
          title={`${logsFor.name} container logs`}
          description="Tail of the running container's stdout/stderr."
          footer={
            <Button variant="secondary" size="sm" onClick={() => logs.refetch()}>
              Refresh
            </Button>
          }
        >
          {logs.isLoading ? (
            <div className="flex items-center gap-2 text-sm text-fg-muted">
              <RefreshCw className="h-4 w-4 animate-spin" />
              Fetching logs...
            </div>
          ) : (
            <pre className="max-h-96 overflow-auto rounded border border-border-default bg-bg-muted p-3 font-mono text-xs leading-relaxed text-fg-muted">
              {logs.data?.logs || "No logs."}
            </pre>
          )}
        </Dialog>
      ) : null}
    </div>
  );
}

function McpDiagnosticsPanel({
  mcp,
  events,
}: {
  mcp: McpOut;
  events: ReturnType<typeof useMcpEvents>;
}) {
  // Secrets are stripped from container.env, so count them from redacted_env too.
  const envCount = Object.keys(mcp.container.env ?? {}).length + (mcp.redacted_env?.length ?? 0);
  return (
    <Card>
      <CardHeader
        title={`${mcp.name} diagnostics`}
        description="Connection phase, retry timing, container config, and recent events"
      />
      <CardBody className="flex flex-col gap-4">
        <div className="grid gap-3 md:grid-cols-4">
          <DiagnosticItem label="Phase" value={mcp.phase ?? mcp.status ?? "unknown"} />
          <DiagnosticItem label="Code" value={mcp.diagnostic?.code ?? "-"} />
          <DiagnosticItem label="Last attempt" value={formatEpochSec(mcp.last_attempt_at)} />
          <DiagnosticItem label="Next retry" value={formatEpochSec(mcp.next_retry_at)} />
        </div>
        <div className="rounded border border-border-default bg-bg-muted px-3 py-2">
          <p className="mb-1 text-xs font-medium uppercase tracking-wide text-fg-muted">
            Container
          </p>
          <code className="break-all font-mono text-xs text-fg-muted">
            {mcp.container.image}:{mcp.container.tag ?? "latest"}
            {mcp.container.command?.length ? ` ${mcp.container.command.join(" ")}` : ""}
          </code>
          {mcp.transport === "http" ? (
            <code className="mt-1 block break-all font-mono text-xs text-fg-muted">
              {mcp.endpoint ??
                `http://<container>:${mcp.container_port ?? mcp.container.http?.container_port ?? "?"}${
                  mcp.container.http?.path ?? "/mcp"
                }`}
            </code>
          ) : null}
          <div className="mt-2 flex flex-wrap gap-1.5">
            {mcp.persistent ? <Badge tone="warn">persistent</Badge> : <Badge tone="neutral">ephemeral</Badge>}
            <Badge tone="neutral">{mcp.transport}</Badge>
            <Badge tone="neutral">{mcp.container.network ?? "bridge"}</Badge>
            {mcp.container.user ? <Badge tone="neutral">user: {mcp.container.user}</Badge> : null}
            <Badge tone="neutral">pull: {mcp.container.pull_policy ?? "missing"}</Badge>
            {envCount ? <Badge tone="neutral">{envCount} env vars</Badge> : null}
            {(mcp.container.mounts ?? []).length ? (
              <Badge tone="neutral">{(mcp.container.mounts ?? []).length} mounts</Badge>
            ) : null}
            {(mcp.container.volumes ?? []).length ? (
              <Badge tone="neutral">{(mcp.container.volumes ?? []).length} volumes</Badge>
            ) : null}
          </div>
        </div>
        {mcp.diagnostic?.message ? (
          <div className="rounded border border-border-default px-3 py-2 text-sm text-fg-muted">
            {mcp.diagnostic.message}
          </div>
        ) : null}
        <div className="overflow-x-auto">
          <table className="w-full min-w-[700px] text-sm">
            <thead>
              <tr className="border-b border-border-default">
                <th className="px-3 py-2 text-left text-xs font-semibold uppercase tracking-wide text-fg-muted">Time</th>
                <th className="px-3 py-2 text-left text-xs font-semibold uppercase tracking-wide text-fg-muted">Operation</th>
                <th className="px-3 py-2 text-left text-xs font-semibold uppercase tracking-wide text-fg-muted">Status</th>
                <th className="px-3 py-2 text-left text-xs font-semibold uppercase tracking-wide text-fg-muted">Code</th>
                <th className="px-3 py-2 text-left text-xs font-semibold uppercase tracking-wide text-fg-muted">Message</th>
              </tr>
            </thead>
            <tbody>
              {events.data?.map((event) => (
                <tr key={event.id} className="border-b border-border-default last:border-0">
                  <td className="px-3 py-2 text-fg-muted">{new Date(event.ts).toLocaleString()}</td>
                  <td className="px-3 py-2">{event.operation}</td>
                  <td className="px-3 py-2">
                    <Badge tone={event.status === "ok" ? "success" : "danger"}>{event.status}</Badge>
                  </td>
                  <td className="px-3 py-2 font-mono text-xs text-fg-muted">{event.diagnostic_code}</td>
                  <td className="px-3 py-2 text-fg-muted">{event.diagnostic_message}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {events.isLoading ? <p className="py-4 text-center text-sm text-fg-muted">Loading events...</p> : null}
          {!events.isLoading && (!events.data || events.data.length === 0) ? (
            <p className="py-4 text-center text-sm text-fg-muted">No diagnostic events yet.</p>
          ) : null}
        </div>
      </CardBody>
    </Card>
  );
}

function DiagnosticItem({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded border border-border-default px-3 py-2">
      <p className="text-xs font-medium uppercase tracking-wide text-fg-muted">{label}</p>
      <p className="mt-1 truncate text-sm text-fg">{value}</p>
    </div>
  );
}
