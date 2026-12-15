import { Link, useNavigate, useSearch } from "@tanstack/react-router";
import { Badge } from "@ui/ui/Badge";
import { Button } from "@ui/ui/Button";
import { type Column, DataTable } from "@ui/ui/DataTable";
import { Dialog } from "@ui/ui/Dialog";
import { EmptyState } from "@ui/ui/EmptyState";
import { ApiErrorView } from "@ui/ui/ErrorState";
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
import { useMemo, useState } from "react";
import { toast } from "sonner";
import {
  useAuthRole,
  useContainerLogs,
  useDeleteMcp,
  useMcpEvents,
  useMcps,
  usePreflightMcp,
  usePullMcpImage,
  useReconnectMcp,
  useTestMcp,
  useUpdateMcp,
} from "../../api/hooks";
import type { McpConnectionEventOut, McpOut } from "../../api/types";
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
import { DeleteDialog, ResourceCard } from "../../components/ui/resource";
import { useWorkspace } from "../../contexts/workspace-context";
import { getMcpIcon } from "../../lib/mcp-icons";
import type {
  ConfiguredMcpSearch,
  McpEnabledFilter,
  McpHealthFilter,
  McpSortKey,
} from "../../lib/route-search";
import { countLabel, errorDetail, formatEpochSec, formatRelative } from "../../lib/utils";
import { McpFormDialog } from "./mcp-form-dialog";

type SortKey = McpSortKey;
type HealthFilter = McpHealthFilter;
type ActionKey = "toggle" | "preflight" | "test" | "pull" | "reconnect" | "delete";
type LastOp = {
  kind: "preflight" | "test" | "pull" | "reconnect";
  ok: boolean;
  at: number;
  summary: string;
  detail?: string;
};

function isConnected(mcp: McpOut): boolean {
  return mcp.status === "connected";
}

function needsAttention(mcp: McpOut): boolean {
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

function isRetrying(mcp: McpOut): boolean {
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

function effectiveStatus(mcp: McpOut): string {
  if (!mcp.enabled) return "disabled";
  return mcp.status ?? "unknown";
}

function attentionRank(mcp: McpOut): number {
  if (needsAttention(mcp)) return 0;
  if (isRetrying(mcp)) return 1;
  if (!mcp.enabled) return 3;
  if (isConnected(mcp)) return 4;
  return 2;
}

function healthSummary(mcp: McpOut): { text: string; tone: "danger" | "warn" | "muted" } | null {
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

export function ConfiguredPage() {
  const { workspace } = useWorkspace();
  const { isAdmin: canManageMcps } = useAuthRole();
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
  const [disableTarget, setDisableTarget] = useState<McpOut | null>(null);
  const [detailsId, setDetailsId] = useState<number | null>(null);
  const [logsFor, setLogsFor] = useState<McpOut | null>(null);

  // Search text + filters + sort are URL state, derived on every render.
  // Absent params render the old useState defaults with no mount writes.
  const navigate = useNavigate();
  const search = useSearch({ from: "/protected/mcps/configured" });
  const query = search.q ?? "";
  const healthFilter: HealthFilter = search.health ?? "all";
  const enabledFilter: McpEnabledFilter = search.enabled ?? "all";
  const sortKey: SortKey = search.sort ?? "attention";
  const updateSearch = (next: Partial<ConfiguredMcpSearch>, replace = false) => {
    void navigate({
      to: "/mcps/configured",
      replace,
      search: (prev) => ({ ...prev, ...next }),
    });
  };
  const [busy, setBusy] = useState<Record<string, boolean>>({});
  const [lastOps, setLastOps] = useState<Record<number, LastOp>>({});

  const rows = mcps.data ?? [];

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

  const stats = useMemo(() => {
    const total = rows.length;
    const attention = rows.filter(needsAttention).length;
    const retrying = rows.filter(isRetrying).length;
    const connected = rows.filter((m) => m.enabled && isConnected(m)).length;
    const disabled = rows.filter((m) => !m.enabled).length;
    return { total, attention, retrying, connected, disabled };
  }, [rows]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    let list = rows.filter((m) => {
      if (q) {
        const hay = [
          m.name,
          m.description ?? "",
          m.catalog_key ?? "",
          m.endpoint ?? "",
          m.diagnostic?.code ?? "",
          m.diagnostic?.message ?? "",
          m.error ?? "",
        ]
          .join(" ")
          .toLowerCase();
        if (!hay.includes(q)) return false;
      }
      if (enabledFilter === "enabled" && !m.enabled) return false;
      if (enabledFilter === "disabled" && m.enabled) return false;
      if (healthFilter === "needs_attention" && !needsAttention(m)) return false;
      if (healthFilter === "connected" && !(m.enabled && isConnected(m))) return false;
      if (healthFilter === "disabled" && m.enabled) return false;
      if (healthFilter === "retrying" && !isRetrying(m)) return false;
      return true;
    });

    const cmp = (a: McpOut, b: McpOut) => {
      switch (sortKey) {
        case "name":
          return a.name.localeCompare(b.name);
        case "status":
          return (
            effectiveStatus(a).localeCompare(effectiveStatus(b)) || a.name.localeCompare(b.name)
          );
        case "tools":
          return (b.tool_count ?? 0) - (a.tool_count ?? 0) || a.name.localeCompare(b.name);
        case "last_seen":
          return (b.last_seen ?? 0) - (a.last_seen ?? 0) || a.name.localeCompare(b.name);
        case "enabled":
          return Number(b.enabled) - Number(a.enabled) || a.name.localeCompare(b.name);
        default:
          return attentionRank(a) - attentionRank(b) || a.name.localeCompare(b.name);
      }
    };
    list = [...list].sort(cmp);
    return list;
  }, [rows, query, healthFilter, enabledFilter, sortKey]);

  const noteLastOp = (id: number, op: LastOp) => {
    setLastOps((prev) => ({ ...prev, [id]: op }));
  };

  const applyEnabled = async (mcp: McpOut, enabled: boolean) => {
    if (!canManageMcps) return;
    setBusyFlag(mcp.id, "toggle", true);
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
      toast.success(`${mcp.name} ${enabled ? "enabled" : "disabled"}`);
    } catch (err) {
      toast.error("Failed to update MCP", { description: errorDetail(err) });
    } finally {
      setBusyFlag(mcp.id, "toggle", false);
    }
  };

  const onToggleEnabled = (mcp: McpOut, enabled: boolean) => {
    if (!canManageMcps) return;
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
                  void runTest(p);
                }}
                disabled={isBusy(p.id, "test")}
              >
                <Play className="h-4 w-4" />
                {isBusy(p.id, "test") ? "Testing connection…" : "Test connection"}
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
              {!p.enabled ? <span className="text-xs text-fg-muted">intentional</span> : null}
            </div>
            <span className="text-xs text-fg-muted">Phase: {p.phase ?? "—"}</span>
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

  const headerActions = canManageMcps ? (
    <div className="flex items-center gap-2">
      <Button variant="secondary" size="sm" asChild>
        <Link to="/mcps/catalog">Browse catalog</Link>
      </Button>
      <Button size="sm" onClick={() => setCreateOpen(true)}>
        <Plus className="h-4 w-4" />
        Add MCP
      </Button>
    </div>
  ) : (
    <Button variant="secondary" size="sm" asChild>
      <Link to="/mcps/catalog">Browse catalog</Link>
    </Button>
  );

  const hasActiveFilters =
    Boolean(query.trim()) || healthFilter !== "all" || enabledFilter !== "all";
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
          <Button
            variant="secondary"
            size="sm"
            onClick={() => updateSearch({ q: undefined, health: "all", enabled: "all" })}
          >
            Clear filters
          </Button>
        )
      }
    />
  );

  const showCollectionTools = !mcps.isLoading && !mcps.isError && rows.length > 0;

  return (
    <div className="flex flex-col gap-4">
      {!canManageMcps ? (
        <div className="rounded-md border border-border-default bg-bg-muted/40 px-4 py-3 text-sm text-fg-muted">
          You have read-only access to configured MCPs in this workspace. Creating, editing,
          diagnostics, and lifecycle actions are available to superadmins.
        </div>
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
            <Button
              variant="ghost"
              size="sm"
              className="md:mb-0.5"
              onClick={() => updateSearch({ q: undefined, health: "all", enabled: "all" })}
            >
              Clear
            </Button>
          ) : null}
        </div>
      ) : null}

      <ResourceCard
        title="Configured MCPs"
        caption="Configured MCP servers in this workspace"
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
                  <McpDiagnosticsPanel mcp={p} lastOp={lastOps[p.id]} />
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
                { label: "Phase", value: p.phase ?? "—" },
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
                  <McpDiagnosticsPanel mcp={p} lastOp={lastOps[p.id]} />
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

      <DeleteDialog
        target={deleting}
        onClose={() => setDeleting(null)}
        mutation={{
          mutateAsync: async (id: number) => {
            setBusyFlag(id, "delete", true);
            try {
              return await deleteMcp.mutateAsync(id);
            } finally {
              setBusyFlag(id, "delete", false);
            }
          },
          isPending: deleteMcp.isPending,
        }}
        title={(p) => `Delete ${p.name}?`}
        description={(p) =>
          `The MCP "${p.name}" will be removed from this workspace and its runtime configuration deleted.`
        }
        successMessage="MCP deleted"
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

function LogsDialog({ mcp, onClose }: { mcp: McpOut; onClose: () => void }) {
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

function McpDiagnosticsPanel({ mcp, lastOp }: { mcp: McpOut; lastOp?: LastOp }) {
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
