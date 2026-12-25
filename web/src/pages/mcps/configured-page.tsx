import { Link } from "@tanstack/react-router";
import { Badge } from "@ui/ui/Badge";
import { Button } from "@ui/ui/Button";
import type { Column } from "@ui/ui/DataTable";
import { Dialog } from "@ui/ui/Dialog";
import { EmptyState } from "@ui/ui/EmptyState";
import { Input, Select } from "@ui/ui/FormField";
import { StatusBadge } from "@ui/ui/StatusBadge";
import { Switch } from "@ui/ui/Switch";
import {
  Activity,
  ChevronDown,
  ChevronUp,
  Container,
  Download,
  Ellipsis,
  Filter,
  Pencil,
  Play,
  Plus,
  RefreshCw,
  Search,
  Trash2,
} from "lucide-react";
import { useState } from "react";
import { useAuthRole, useMcps } from "../../api/hooks";
import type { McpOut } from "../../api/types";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "../../components/ui/dropdown-menu";
import { Icon } from "../../components/ui/icon";
import { MobileRecordCard } from "../../components/ui/mobile-record-card";
import { ResourceCard } from "../../components/ui/resource";
import { RoleNotice } from "../../components/ui/role-notice";
import { useWorkspace } from "../../contexts/workspace-context";
import { countLabel, formatEpochSec, formatRelative } from "../../lib/format";
import { getMcpIcon } from "../../lib/mcp-icons";
import type { McpEnabledFilter, McpHealthFilter, McpSortKey } from "../../lib/route-search";
import { LogsDialog, McpDiagnosticsPanel } from "./configured-diagnostics";
import { MCP_REFETCH_INTERVAL_MS } from "./configured-types";
import { McpDeleteDialog } from "./mcp-delete-dialog";
import { McpFormDialog } from "./mcp-form-dialog";
import { effectiveStatus, healthSummary, isConnected, isRetrying, phaseHelp } from "./mcp-health";
import { useConfiguredMcpActions } from "./use-configured-mcp-actions";
import { useMcpFilters } from "./use-mcp-filters";

type SortKey = McpSortKey;
type HealthFilter = McpHealthFilter;
export function ConfiguredPage() {
  const { workspace } = useWorkspace();
  const { isAdmin: canManageMcps, ready: roleReady } = useAuthRole();
  const mcps = useMcps(workspace?.id ?? 0, { refetchInterval: MCP_REFETCH_INTERVAL_MS });
  const {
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
  } = useConfiguredMcpActions({ workspaceId: workspace?.id ?? 0, canManage: canManageMcps });

  const [createOpen, setCreateOpen] = useState(false);
  const [editing, setEditing] = useState<McpOut | null>(null);
  const [deleting, setDeleting] = useState<McpOut | null>(null);
  const [detailsId, setDetailsId] = useState<number | null>(null);
  const [logsFor, setLogsFor] = useState<McpOut | null>(null);

  const rows = mcps.data ?? [];

  const {
    query,
    healthFilter,
    enabledFilter,
    sortKey,
    updateSearch,
    clearFilters,
    hasActiveFilters,
    stats,
    filtered,
  } = useMcpFilters(rows);

  const mcpEnabled = (p: McpOut) => (
    <div className="flex items-center gap-2">
      <Switch
        aria-label={`Enable ${p.name}`}
        checked={p.enabled}
        onCheckedChange={(value) => onToggleEnabled(p, value)}
        disabled={!canManageMcps || isBusy(p.id, "toggle")}
      />
      {isBusy(p.id, "toggle") ? (
        <RefreshCw className="h-3.5 w-3.5 animate-spin text-fg-muted" aria-label="Updating" />
      ) : null}
    </div>
  );

  const mcpActions = (p: McpOut) => {
    const expanded = detailsId === p.id;
    const busyAny = isRowBusy(p.id);
    return (
      <div className="flex items-center justify-end gap-1">
        {canManageMcps ? (
          <Button
            variant="ghost"
            size="icon"
            title={expanded ? "Hide details" : "Show details"}
            aria-label={expanded ? `Hide details for ${p.name}` : `Show details for ${p.name}`}
            aria-expanded={expanded}
            onClick={() => setDetailsId((id) => (id === p.id ? null : p.id))}
          >
            {expanded ? <ChevronUp className="h-4 w-4" /> : <ChevronDown className="h-4 w-4" />}
          </Button>
        ) : null}
        {canManageMcps ? (
          <Button
            variant="ghost"
            size="icon"
            title="Edit MCP"
            aria-label={`Edit ${p.name}`}
            onClick={() => setEditing(p)}
            disabled={busyAny}
          >
            <Pencil className="h-4 w-4" />
          </Button>
        ) : null}
        {canManageMcps ? (
          <Button
            variant="ghost"
            size="icon"
            title="Test connection"
            aria-label={`Test connection for ${p.name}`}
            onClick={() => {
              void runTest(p);
            }}
            disabled={busyAny || isBusy(p.id, "test")}
          >
            {isBusy(p.id, "test") ? (
              <RefreshCw className="h-4 w-4 animate-spin" />
            ) : (
              <Play className="h-4 w-4" />
            )}
          </Button>
        ) : null}
        {canManageMcps ? (
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button
                variant="ghost"
                size="icon"
                aria-label={`More actions for ${p.name}`}
                title="More actions"
                disabled={busyAny && !expanded}
              >
                {busyAny ? (
                  <RefreshCw className="h-4 w-4 animate-spin" />
                ) : (
                  <Ellipsis className="h-4 w-4" />
                )}
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              <DropdownMenuLabel>Diagnostics & lifecycle</DropdownMenuLabel>
              <DropdownMenuItem
                onSelect={() => {
                  void runPreflight(p);
                }}
                disabled={isBusy(p.id, "preflight")}
              >
                <Activity className="h-4 w-4" />
                {isBusy(p.id, "preflight") ? "Running preflight…" : "Run preflight"}
              </DropdownMenuItem>
              <DropdownMenuItem
                onSelect={() => {
                  void runPull(p);
                }}
                disabled={isBusy(p.id, "pull")}
              >
                <Download className="h-4 w-4" />
                {isBusy(p.id, "pull") ? "Pulling image…" : "Pull image"}
              </DropdownMenuItem>
              <DropdownMenuItem
                onSelect={() => {
                  void runReconnect(p);
                }}
                disabled={isBusy(p.id, "reconnect")}
              >
                <RefreshCw className="h-4 w-4" />
                {isBusy(p.id, "reconnect") ? "Reconnecting…" : "Reconnect"}
              </DropdownMenuItem>
              <DropdownMenuItem onSelect={() => setLogsFor(p)}>
                <Container className="h-4 w-4" />
                View container logs
              </DropdownMenuItem>
              <DropdownMenuSeparator />
              <DropdownMenuItem
                destructive
                onSelect={() => setDeleting(p)}
                disabled={isBusy(p.id, "delete")}
              >
                <Trash2 className="h-4 w-4" />
                Delete MCP
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        ) : null}
      </div>
    );
  };

  const panelTestAction = (p: McpOut) => (
    <Button
      variant="secondary"
      size="sm"
      onClick={() => {
        void runTest(p);
      }}
      disabled={isRowBusy(p.id)}
      loading={isBusy(p.id, "test")}
    >
      <Play className="h-4 w-4" />
      Test connection
    </Button>
  );

  const columns: Column<McpOut>[] = [
    {
      id: "name",
      header: "MCP",
      cell: (p) => {
        const summary = healthSummary(p);
        const endpoint =
          p.endpoint ??
          (p.transport === "http"
            ? `http://<container>:${p.container_port ?? p.container.http?.container_port ?? "?"}${
                p.container.http?.path ?? "/mcp"
              }`
            : null);
        return (
          <div className="flex min-w-0 max-w-112 items-start gap-2.5">
            <Icon
              name={getMcpIcon(p.catalog_key ?? p.name)}
              category="mcp"
              size={20}
              className="mt-0.5 shrink-0"
            />
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                <p className="font-medium text-fg">{p.name}</p>
                {p.catalog_key ? (
                  <span className="rounded bg-bg-muted px-1.5 py-0.5 font-mono text-caption text-fg-muted">
                    {p.catalog_key}
                  </span>
                ) : null}
                {p.persistent ? <Badge variant="warning">persistent</Badge> : null}
              </div>
              {p.description ? (
                <p className="truncate text-xs text-fg-muted" title={p.description}>
                  {p.description}
                </p>
              ) : null}
              {endpoint ? (
                <p className="truncate font-mono text-caption text-fg-faint" title={endpoint}>
                  {endpoint}
                </p>
              ) : null}
              {summary ? (
                <p
                  className={
                    summary.tone === "danger"
                      ? "mt-1 text-xs text-danger-700"
                      : summary.tone === "warn"
                        ? "mt-1 text-xs text-warning-700"
                        : "mt-1 text-xs text-fg-muted"
                  }
                  title={summary.text}
                >
                  {summary.text}
                </p>
              ) : null}
            </div>
          </div>
        );
      },
    },
    {
      id: "status",
      header: "Health",
      cell: (p) => {
        const op = lastOps[p.id];
        return (
          <div className="flex min-w-44 flex-col gap-1">
            <div className="flex flex-wrap items-center gap-1.5">
              <StatusBadge status={effectiveStatus(p)} />
              {!p.enabled ? (
                <span
                  className="text-xs text-fg-muted"
                  title="Disabled by an administrator; this MCP is not exposed to agents."
                >
                  disabled by admin
                </span>
              ) : null}
            </div>
            <span className="text-xs text-fg-muted" title={phaseHelp(p.phase)}>
              Phase: {p.phase ?? "—"}
            </span>
            {p.diagnostic?.code ? (
              <span className="font-mono text-caption text-fg-faint" title={p.diagnostic.code}>
                {p.diagnostic.code}
              </span>
            ) : null}
            {op ? (
              <span
                className={op.ok ? "text-caption text-fg-muted" : "text-caption text-danger-700"}
                title={op.detail ? `${op.summary} — ${op.detail}` : op.summary}
              >
                {op.summary}
              </span>
            ) : null}
          </div>
        );
      },
    },
    {
      id: "tools",
      header: "Tools",
      cell: (p) => <span className="text-fg-muted">{p.tool_count ?? 0}</span>,
    },
    {
      id: "last_seen",
      header: "Last seen",
      cell: (p) => (
        <div className="flex flex-col">
          <span className="text-fg-muted">{formatEpochSec(p.last_seen)}</span>
          {p.next_retry_at && p.enabled && isRetrying(p) ? (
            <span className="text-xs text-warning-700">
              Retry {formatRelative(p.next_retry_at)}
            </span>
          ) : null}
          {p.last_attempt_at ? (
            <span className="text-caption text-fg-faint">
              Last attempt {formatRelative(p.last_attempt_at)}
            </span>
          ) : null}
        </div>
      ),
    },
    {
      id: "enabled",
      header: "Enabled",
      cell: mcpEnabled,
    },
    {
      id: "actions",
      header: "Actions",
      className: "text-right",
      cell: mcpActions,
    },
  ];

  const headerActions = (
    <div className="flex items-center gap-2">
      <Button
        variant="secondary"
        size="sm"
        onClick={() => {
          void mcps.refetch();
        }}
        title="Refresh MCP list"
      >
        <RefreshCw className="h-4 w-4" />
        Refresh
      </Button>
      <Button variant="secondary" size="sm" asChild>
        <Link to="/mcps/catalog">Browse catalog</Link>
      </Button>
      {canManageMcps ? (
        <Button size="sm" onClick={() => setCreateOpen(true)}>
          <Plus className="h-4 w-4" />
          Add MCP
        </Button>
      ) : null}
    </div>
  );

  const emptyState = (
    <EmptyState
      icon={<Icon name="server" category="ui" size={32} />}
      title={rows.length === 0 ? "No MCPs configured yet" : "No MCPs match your filters"}
      description={
        rows.length === 0
          ? canManageMcps
            ? "Add an MCP from the catalog to expose its tools through this workspace. You can test and diagnose it from here once added."
            : "No MCP servers have been configured in this workspace yet."
          : "Try adjusting your search or filters to find the MCP you are looking for."
      }
      action={
        rows.length === 0 ? (
          <div className="flex flex-wrap items-center justify-center gap-2">
            <Button variant={canManageMcps ? "secondary" : "primary"} size="sm" asChild>
              <Link to="/mcps/catalog">Browse catalog</Link>
            </Button>
            {canManageMcps ? (
              <Button size="sm" onClick={() => setCreateOpen(true)}>
                <Plus className="h-4 w-4" />
                Add MCP
              </Button>
            ) : null}
          </div>
        ) : (
          <Button variant="secondary" size="sm" onClick={() => clearFilters()}>
            Clear filters
          </Button>
        )
      }
    />
  );

  const showCollectionTools = !mcps.isLoading && !mcps.isError && rows.length > 0;

  return (
    <div className="flex flex-col gap-4">
      {roleReady && !canManageMcps ? (
        <RoleNotice title="Read-only access">
          You can inspect configured MCPs in this workspace, but creating, editing, diagnostics and
          lifecycle actions require the superadmin role. Ask a superadmin if you need a change.
        </RoleNotice>
      ) : null}

      {showCollectionTools ? (
        <div className="scrollbar-thin flex items-center gap-2 overflow-x-auto pb-1 sm:flex-wrap sm:overflow-visible sm:pb-0">
          <SummaryChip label="Total" value={stats.total} />
          <SummaryChip label="Connected" value={stats.connected} tone="success" />
          <SummaryChip
            label="Needs attention"
            value={stats.attention}
            tone={stats.attention ? "danger" : "neutral"}
          />
          <SummaryChip
            label="Retrying / connecting"
            value={stats.retrying}
            tone={stats.retrying ? "warn" : "neutral"}
          />
          <SummaryChip label="Disabled" value={stats.disabled} />
        </div>
      ) : null}

      {showCollectionTools ? (
        <div className="flex flex-col gap-3 rounded-lg border border-border-default bg-bg-surface p-3 md:flex-row md:items-end">
          <div className="flex-1">
            <label
              className="mb-1 flex items-center gap-1.5 text-xs font-medium text-fg-muted"
              htmlFor="mcp-search"
            >
              <Search className="h-3.5 w-3.5" aria-hidden="true" /> Search
            </label>
            <Input
              id="mcp-search"
              value={query}
              onChange={(e) => updateSearch({ q: e.target.value || undefined }, true)}
              placeholder="Search name, catalog key, endpoint, or diagnostics"
              aria-label="Search configured MCPs"
            />
          </div>
          <div className="grid grid-cols-2 gap-3 md:flex md:flex-none">
            <div>
              <label
                className="mb-1 flex items-center gap-1.5 text-xs font-medium text-fg-muted"
                htmlFor="mcp-health-filter"
              >
                <Filter className="h-3.5 w-3.5" aria-hidden="true" /> Health
              </label>
              <Select
                id="mcp-health-filter"
                value={healthFilter}
                onChange={(e) => updateSearch({ health: e.target.value as HealthFilter })}
                aria-label="Filter by health"
              >
                <option value="all">All</option>
                <option value="needs_attention">Needs attention</option>
                <option value="retrying">Retrying / connecting</option>
                <option value="connected">Connected</option>
                <option value="disabled">Disabled</option>
              </Select>
            </div>
            <div>
              <label
                className="mb-1 block text-xs font-medium text-fg-muted"
                htmlFor="mcp-enabled-filter"
              >
                State
              </label>
              <Select
                id="mcp-enabled-filter"
                value={enabledFilter}
                onChange={(e) => updateSearch({ enabled: e.target.value as McpEnabledFilter })}
                aria-label="Filter by enabled state"
              >
                <option value="all">All</option>
                <option value="enabled">Enabled</option>
                <option value="disabled">Disabled</option>
              </Select>
            </div>
            <div className="col-span-2 md:col-span-1">
              <label className="mb-1 block text-xs font-medium text-fg-muted" htmlFor="mcp-sort">
                Sort
              </label>
              <Select
                id="mcp-sort"
                value={sortKey}
                onChange={(e) => updateSearch({ sort: e.target.value as SortKey })}
                aria-label="Sort MCPs"
              >
                <option value="attention">Attention first</option>
                <option value="name">Name</option>
                <option value="status">Status</option>
                <option value="tools">Tool count</option>
                <option value="last_seen">Last seen</option>
                <option value="enabled">Enabled state</option>
              </Select>
            </div>
          </div>
          {hasActiveFilters ? (
            <Button variant="ghost" size="sm" className="md:mb-0.5" onClick={() => clearFilters()}>
              Clear
            </Button>
          ) : null}
        </div>
      ) : null}

      <ResourceCard
        title="Configured MCPs"
        caption={`Configured MCP servers in this workspace. Refreshes automatically every ${MCP_REFETCH_INTERVAL_MS / 1000} seconds while this page is visible.`}
        countLabel={
          mcps.isError
            ? "—"
            : rows.length === filtered.length
              ? countLabel(rows.length, "MCP", "MCPs")
              : `${filtered.length} of ${countLabel(rows.length, "MCP", "MCPs")}`
        }
        actions={headerActions}
        columns={columns}
        data={filtered}
        keyExtractor={(p) => p.id}
        loading={mcps.isLoading}
        error={mcps.error}
        onRetry={() => {
          void mcps.refetch();
        }}
        emptyState={emptyState}
        isRowExpanded={(p) => detailsId === p.id}
        renderExpandedRow={
          canManageMcps
            ? (p) => (
                <div className="border-t border-border-default bg-bg-surface px-4 py-4">
                  <McpDiagnosticsPanel
                    mcp={p}
                    lastOp={lastOps[p.id]}
                    actions={panelTestAction(p)}
                  />
                </div>
              )
            : undefined
        }
        renderCard={(p) => {
          const summary = healthSummary(p);
          const endpoint =
            p.endpoint ??
            (p.transport === "http"
              ? `http://<container>:${p.container_port ?? p.container.http?.container_port ?? "?"}${
                  p.container.http?.path ?? "/mcp"
                }`
              : null);
          return (
            <MobileRecordCard
              title={
                <span className="flex items-center gap-2">
                  <Icon
                    name={getMcpIcon(p.catalog_key ?? p.name)}
                    category="mcp"
                    size={20}
                    className="shrink-0"
                  />
                  <span className="truncate">{p.name}</span>
                </span>
              }
              subtitle={p.catalog_key ?? p.description ?? undefined}
              status={<StatusBadge status={effectiveStatus(p)} />}
              meta={[
                { label: "Tools", value: p.tool_count ?? 0 },
                {
                  label: "Phase",
                  value: p.phase ? <span title={phaseHelp(p.phase)}>{p.phase}</span> : "—",
                },
                { label: "Last seen", value: formatEpochSec(p.last_seen) },
                {
                  label: "Endpoint",
                  value: endpoint ? (
                    <span className="font-mono text-caption" title={endpoint}>
                      {endpoint}
                    </span>
                  ) : (
                    "—"
                  ),
                },
              ]}
              actions={
                <>
                  {mcpEnabled(p)}
                  {mcpActions(p)}
                </>
              }
            >
              {summary ? (
                <p
                  className={
                    summary.tone === "danger"
                      ? "text-xs text-danger-700"
                      : summary.tone === "warn"
                        ? "text-xs text-warning-700"
                        : "text-xs text-fg-muted"
                  }
                >
                  {summary.text}
                </p>
              ) : null}
              {detailsId === p.id ? (
                <div className="rounded-md border border-border-default bg-bg-surface p-3">
                  <McpDiagnosticsPanel
                    mcp={p}
                    lastOp={lastOps[p.id]}
                    actions={panelTestAction(p)}
                  />
                </div>
              ) : null}
            </MobileRecordCard>
          );
        }}
      />

      {editing ? (
        <McpFormDialog
          open={editing !== null}
          onOpenChange={(open) => !open && setEditing(null)}
          mcp={editing}
          onSaved={() => {}}
        />
      ) : null}

      <McpFormDialog open={createOpen} onOpenChange={setCreateOpen} onSaved={() => {}} />

      <McpDeleteDialog
        key={deleting?.id ?? "none"}
        target={deleting}
        onClose={() => setDeleting(null)}
        mutation={{
          mutateAsync: runDelete,
          isPending: deleting ? isBusy(deleting.id, "delete") : false,
        }}
        onDeleted={() => {
          if (detailsId && deleting && detailsId === deleting.id) setDetailsId(null);
        }}
      />

      {disableTarget ? (
        <Dialog
          open={disableTarget !== null}
          onOpenChange={(open) => !open && setDisableTarget(null)}
          title={`Disable ${disableTarget.name}?`}
          description="Disabling stops this MCP from being exposed to agents in the workspace until it is enabled again."
          footer={
            <>
              <Button variant="secondary" onClick={() => setDisableTarget(null)}>
                Cancel
              </Button>
              <Button
                variant="danger"
                onClick={() => {
                  const target = disableTarget;
                  setDisableTarget(null);
                  void applyEnabled(target, false);
                }}
              >
                Disable MCP
              </Button>
            </>
          }
        >
          <p className="text-sm text-fg-muted">
            This MCP is currently{" "}
            {isConnected(disableTarget)
              ? "connected"
              : isRetrying(disableTarget)
                ? "connecting/retrying"
                : "active"}
            {(disableTarget.tool_count ?? 0) > 0
              ? ` and exposes ${countLabel(disableTarget.tool_count ?? 0, "tool")}`
              : ""}
            . Agents may lose access to its tools immediately.
          </p>
        </Dialog>
      ) : null}

      {canManageMcps && logsFor ? (
        <LogsDialog mcp={logsFor} onClose={() => setLogsFor(null)} />
      ) : null}
    </div>
  );
}

function SummaryChip({
  label,
  value,
  tone = "neutral",
}: {
  label: string;
  value: number;
  tone?: "neutral" | "success" | "danger" | "warn";
}) {
  const toneClass =
    tone === "danger"
      ? "border-danger-500/30 bg-danger-500/10 text-danger-700"
      : tone === "warn"
        ? "border-warning-500/30 bg-warning-500/10 text-warning-700"
        : tone === "success"
          ? "border-accent-500/30 bg-accent-500/10 text-accent-700"
          : "border-border-default bg-bg-surface text-fg";
  return (
    <div
      className={`inline-flex shrink-0 items-center gap-2 rounded-md border px-3 py-1.5 text-sm ${toneClass}`}
    >
      <span className="text-xs opacity-80">{label}</span>
      <span className="font-semibold">{value}</span>
    </div>
  );
}
