import { useNavigate, useSearch } from "@tanstack/react-router";
import { PageLayout } from "@ui/layout/PageLayout";
import { Button } from "@ui/ui/Button";
import { Card, CardBody } from "@ui/ui/Card";
import { Input } from "@ui/ui/FormField";
import { type ReactNode, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useAuditQuery, useMcps, useUserAuditInfinite, useWorkspaceRole } from "../../api/hooks";
import type { AuditEntry, AuditResponse } from "../../api/types";
import { useWorkspace } from "../../contexts/workspace-context";
import type { AuditSearch } from "../../lib/route-search";
import { countLabel, errorDetail } from "../../lib/utils";
import {
  applyTimeBounds,
  buildBaseQuery,
  rangeBounds,
  stripLimitOffset,
  TIME_RANGES,
  type TimeRangeValue,
  toggleSqlCondition,
} from "./audit-range";
import { FieldDiscovery } from "./filter-sidebar";
import { QueryEditor } from "./query-editor";
import { ResultsTable } from "./results-table";
import { SpoolPendingBanner } from "./spool-pending-banner";

export function AuditPage() {
  const { workspace } = useWorkspace();
  const { isAdmin } = useWorkspaceRole(workspace?.id);
  const navigate = useNavigate();
  // Preset + SQL text are URL state: derived from route search on every render, never copied into useState. Absent params render exactly the pre-migration defaults (24h preset, seeded query) with no mount writes.
  const search = useSearch({ from: "/protected/audit" });
  const preset: TimeRangeValue = search.range ?? "24h";
  // Seeded query when no explicit q param is present. Memoised per preset so its absolute epoch bounds are captured once (parity with the old useState initializer) and do not tick while the page stays open.
  const seededQuery = useMemo(() => buildBaseQuery(rangeBounds(preset, Date.now())), [preset]);
  const query = search.q ?? seededQuery;
  const [sqlRows, setSqlRows] = useState<AuditEntry[]>([]);
  const [sqlError, setSqlError] = useState<string | null>(null);
  const [sqlSpool, setSqlSpool] = useState<AuditResponse["spool_pending"]>(null);
  const [sqlExecuted, setSqlExecuted] = useState(false);
  const [visibleCount, setVisibleCount] = useState(100);

  const sqlMutation = useAuditQuery();

  const runSqlText = useCallback(
    (text: string) => {
      const trimmed = text.trim();
      if (!trimmed) return;
      setSqlError(null);
      setSqlSpool(null);
      // Strip LIMIT/OFFSET as a safety measure for user-saved queries
      const safeQuery = stripLimitOffset(trimmed);
      sqlMutation.mutate(safeQuery, {
        onSuccess: (response) => {
          setSqlRows(response.rows ?? []);
          setSqlSpool(response.spool_pending ?? null);
          setVisibleCount(100);
          setSqlExecuted(true);
        },
        onError: (err) => {
          setSqlRows([]);
          setSqlSpool(null);
          setSqlExecuted(true);
          setSqlError(errorDetail(err));
        },
      });
    },
    [sqlMutation],
  );

  // Query strings this page wrote itself (typing, preset, field, custom,
  // saved-apply). The auto-run effect below consumes a produced string
  // without executing: those handlers either already executed it (preset,
  // field, custom) or deliberately did not (typing, saved-apply), exactly as
  // the old setQuery calls behaved. Any other query arrival — deep link,
  // Back/Forward, navigation from elsewhere — executes on arrival so the
  // results always match the URL.
  const localQueriesRef = useRef<Set<string>>(new Set());
  const markLocalQuery = useCallback((text: string) => {
    localQueriesRef.current.add(text);
  }, []);

  const writeSearch = useCallback(
    (next: { range?: TimeRangeValue; q?: string }, replace: boolean) => {
      void navigate({
        to: "/audit",
        replace,
        search: (prev) => ({ ...prev, ...next }),
      });
    },
    [navigate],
  );

  const runSql = useCallback(
    (q?: string | React.MouseEvent<HTMLButtonElement>) => {
      const text = typeof q === "string" ? q : query;
      if (text !== query) {
        // Ctrl/Cmd+Enter executes the live editor text, which can lead the
        // URL by the latest keystrokes; sync the param (replace) first.
        markLocalQuery(text);
        writeSearch({ q: text }, true);
      }
      runSqlText(text);
    },
    [query, runSqlText, markLocalQuery, writeSearch],
  );

  // Execute the derived query when it arrives from outside this page's own
  // handlers: first mount (the old didInit single-shot seed run), deep links,
  // and Back/Forward across presets/queries. lastHandledQueryRef also guards
  // against re-running when the mutation callback identity churns.
  const lastHandledQueryRef = useRef<string | null>(null);
  useEffect(() => {
    if (!isAdmin) return;
    const wasLocal = localQueriesRef.current.delete(query);
    if (query === lastHandledQueryRef.current) return;
    lastHandledQueryRef.current = query;
    if (wasLocal) return;
    runSqlText(query);
  }, [isAdmin, query, runSqlText]);

  // Monaco text edits: replace history (no per-keystroke history flood).
  const handleQueryTextChange = useCallback(
    (text: string) => {
      if (text === query) return;
      markLocalQuery(text);
      writeSearch({ q: text }, true);
    },
    [query, markLocalQuery, writeSearch],
  );

  // Applying a saved query is a discrete choice: push, but do not execute
  // (parity with the old onQueryChange-only behaviour; Run executes it).
  const handleApplySavedQuery = useCallback(
    (text: string) => {
      if (text === query) return;
      markLocalQuery(text);
      writeSearch({ q: text }, false);
    },
    [query, markLocalQuery, writeSearch],
  );

  // Field discovery clicks edit the SQL directly — no separate selection state.
  const handleSelectField = useCallback(
    (field: string, value: string) => {
      const next = toggleSqlCondition(query, field, value);
      markLocalQuery(next);
      writeSearch({ q: next }, false);
      runSqlText(next);
    },
    [query, runSqlText, markLocalQuery, writeSearch],
  );

  const handlePresetChange = (value: TimeRangeValue) => {
    const anchor = Date.now();
    // Update the ts bounds in the current query in place, preserving any
    // conditions the user added via the field palette.
    const next = applyTimeBounds(query, rangeBounds(value, anchor));
    markLocalQuery(next);
    writeSearch({ range: value, q: next }, false);
    runSqlText(next);
  };

  const handleCustomRange = (next: string) => {
    markLocalQuery(next);
    writeSearch({ range: "custom", q: next }, false);
    runSqlText(next);
  };
  const handleExport = (format: "csv" | "json", rows: AuditEntry[]) => {
    if (format === "csv") exportAsCSV(rows);
    else exportAsJSON(rows);
  };

  if (!isAdmin) {
    return <UserAuditView onExport={handleExport} />;
  }

  return (
    <PageLayout
      title="Audit Logs"
      subtitle="Global SQL explorer across all workspaces - tool calls and admin actions"
      maxWidth="xl"
    >
      <div className="flex flex-col gap-6">
        {/* SQL editor on top */}
        <QueryEditor
          query={query}
          onQueryChange={handleQueryTextChange}
          onExecute={runSql}
          isLoading={sqlMutation.isPending}
          preset={preset}
          onPresetChange={handlePresetChange}
          onCustomRangeChange={handleCustomRange}
          onApplySavedQuery={handleApplySavedQuery}
        />

        <SpoolPendingBanner spool={sqlSpool} />

        {/* Results region: field discovery (derived from results) + results table */}
        <div className="flex flex-col-reverse gap-4 lg:flex-row lg:items-start">
          <FieldDiscovery
            rows={sqlRows}
            onSelect={handleSelectField}
            isLoading={sqlMutation.isPending}
          />

          <div className="min-w-0 flex-1">
            <ResultsTable
              mode="sql"
              items={sqlRows.slice(0, visibleCount)}
              total={sqlRows.length}
              hasNextPage={visibleCount < sqlRows.length}
              onLoadMore={() => setVisibleCount((count) => Math.min(count + 100, sqlRows.length))}
              isLoading={sqlMutation.isPending}
              error={sqlError}
              onRetry={runSql}
              onExport={handleExport}
              descriptionOverride={
                sqlExecuted
                  ? `Showing ${Math.min(visibleCount, sqlRows.length)} of ${countLabel(sqlRows.length, "row")}`
                  : "Run the query to see results."
              }
              emptyTitle={sqlExecuted ? "Query returned no rows" : "No results yet"}
              emptyDescription={
                sqlExecuted
                  ? "Adjust the query or widen its time bounds and run it again."
                  : "Click a field value on the left, or press Run to execute the query."
              }
              emptyAction={
                sqlExecuted ? undefined : (
                  <Button size="sm" onClick={runSql} disabled={!query.trim()}>
                    Run query
                  </Button>
                )
              }
            />
          </div>
        </div>
      </div>
    </PageLayout>
  );
}

const AUDIT_STATUS_OPTIONS = ["ok", "error", "denied", "unavailable"] as const;
const AUDIT_SEVERITY_OPTIONS = ["info", "warning", "error"] as const;
const USER_AUDIT_PAGE_SIZE = 100;
const SELECT_CLASS =
  "rounded-md border border-border-default bg-bg-surface px-2 py-1 text-sm text-fg";

function FilterField({ id, label, children }: { id: string; label: string; children: ReactNode }) {
  return (
    <div className="flex flex-col gap-1 text-sm">
      <label htmlFor={id} className="text-fg-muted">
        {label}
      </label>
      {children}
    </div>
  );
}

function UserAuditView({
  onExport,
}: {
  onExport: (format: "csv" | "json", rows: AuditEntry[]) => void;
}) {
  const navigate = useNavigate();
  const search = useSearch({ from: "/protected/audit" });
  const { workspaces, workspace, setWorkspace } = useWorkspace();
  const workspaceId = workspace?.id;
  const preset: TimeRangeValue = search.range ?? "24h";
  const bounds = useMemo(() => rangeBounds(preset), [preset]);
  const mcps = useMcps(workspaceId ?? 0);

  const audit = useUserAuditInfinite(
    {
      workspace_id: workspaceId ?? 0,
      ts_from: bounds.from,
      ts_to: bounds.to,
      operation: search.operation,
      tool: search.tool,
      status: search.status,
      severity: search.severity,
      mcp_id: search.mcp,
      dataset: search.dataset,
      action: search.action,
      limit: USER_AUDIT_PAGE_SIZE,
      offset: 0,
    },
    workspaceId != null,
  );

  // Offset pagination can overlap when new events arrive between pages; the
  // table shows each audit id once while total stays the server's count.
  const rows = useMemo(() => {
    const seen = new Set<string>();
    const items: AuditEntry[] = [];
    for (const page of audit.data?.pages ?? []) {
      for (const item of page.items) {
        if (seen.has(item.id)) continue;
        seen.add(item.id);
        items.push(item);
      }
    }
    return items;
  }, [audit.data]);

  const lastPage = audit.data?.pages[audit.data.pages.length - 1];
  const total = lastPage?.total ?? 0;
  const error = audit.error ? errorDetail(audit.error) : null;
  const activeFilters = [
    search.operation,
    search.tool,
    search.status,
    search.severity,
    search.mcp != null ? String(search.mcp) : undefined,
    search.dataset,
    search.action,
  ].filter((value) => value != null && value !== "").length;

  const setFilter = (key: keyof AuditSearch, value: string | number | undefined) => {
    void navigate({
      to: "/audit",
      replace: true,
      search: (prev) => ({ ...prev, [key]: value === "" ? undefined : value }),
    });
  };

  const resetFilters = () => {
    void navigate({
      to: "/audit",
      replace: true,
      search: (prev) => ({ range: prev.range }),
    });
  };

  return (
    <PageLayout
      title="Audit Logs"
      subtitle={
        workspace
          ? `Read-only audit events for ${workspace.name}`
          : "Read-only audit events for this workspace"
      }
      maxWidth="xl"
    >
      <Card>
        <CardBody className="flex flex-col gap-4">
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <FilterField id="user-audit-workspace" label="Workspace">
              <select
                id="user-audit-workspace"
                value={workspace?.id ?? ""}
                onChange={(event) => setWorkspace(Number(event.target.value))}
                className={SELECT_CLASS}
              >
                {workspaces.length === 0 ? <option value="">No workspaces</option> : null}
                {workspaces.map((ws) => (
                  <option key={ws.id} value={ws.id}>
                    {ws.name}
                  </option>
                ))}
              </select>
            </FilterField>

            <FilterField id="user-audit-range" label="Time range">
              <select
                id="user-audit-range"
                value={preset}
                onChange={(event) => {
                  const value = event.target.value as TimeRangeValue;
                  void navigate({
                    to: "/audit",
                    search: (prev) => ({ ...prev, range: value }),
                  });
                }}
                className={SELECT_CLASS}
              >
                {TIME_RANGES.map((range) => (
                  <option key={range.value} value={range.value}>
                    {range.label}
                  </option>
                ))}
              </select>
            </FilterField>

            <FilterField id="user-audit-status" label="Status">
              <select
                id="user-audit-status"
                value={search.status ?? ""}
                onChange={(event) => setFilter("status", event.target.value)}
                className={SELECT_CLASS}
              >
                <option value="">All statuses</option>
                {AUDIT_STATUS_OPTIONS.map((status) => (
                  <option key={status} value={status}>
                    {status}
                  </option>
                ))}
              </select>
            </FilterField>

            <FilterField id="user-audit-severity" label="Severity">
              <select
                id="user-audit-severity"
                value={search.severity ?? ""}
                onChange={(event) => setFilter("severity", event.target.value)}
                className={SELECT_CLASS}
              >
                <option value="">All severities</option>
                {AUDIT_SEVERITY_OPTIONS.map((severity) => (
                  <option key={severity} value={severity}>
                    {severity}
                  </option>
                ))}
              </select>
            </FilterField>

            <FilterField id="user-audit-mcp" label="MCP">
              <select
                id="user-audit-mcp"
                value={search.mcp ?? ""}
                onChange={(event) =>
                  setFilter("mcp", event.target.value ? Number(event.target.value) : undefined)
                }
                className={SELECT_CLASS}
              >
                <option value="">All MCPs</option>
                {(mcps.data ?? []).map((mcp) => (
                  <option key={mcp.id} value={mcp.id}>
                    {mcp.name}
                  </option>
                ))}
              </select>
            </FilterField>

            <FilterField id="user-audit-operation" label="Operation">
              <Input
                id="user-audit-operation"
                value={search.operation ?? ""}
                onChange={(event) => setFilter("operation", event.target.value)}
                placeholder="e.g. tool_call"
              />
            </FilterField>

            <FilterField id="user-audit-tool" label="Tool">
              <Input
                id="user-audit-tool"
                value={search.tool ?? ""}
                onChange={(event) => setFilter("tool", event.target.value)}
                placeholder="e.g. search"
              />
            </FilterField>

            <FilterField id="user-audit-dataset" label="Dataset">
              <Input
                id="user-audit-dataset"
                value={search.dataset ?? ""}
                onChange={(event) => setFilter("dataset", event.target.value)}
                placeholder="e.g. tool_activity"
              />
            </FilterField>

            <FilterField id="user-audit-action" label="Action">
              <Input
                id="user-audit-action"
                value={search.action ?? ""}
                onChange={(event) => setFilter("action", event.target.value)}
                placeholder="e.g. call"
              />
            </FilterField>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <Button size="sm" variant="secondary" onClick={() => audit.refetch()}>
              Refresh
            </Button>
            <Button
              size="sm"
              variant="secondary"
              onClick={resetFilters}
              disabled={activeFilters === 0}
            >
              Reset filters
            </Button>
            <span className="text-xs text-fg-muted">
              {activeFilters === 0
                ? "No filters applied"
                : `${activeFilters} filter${activeFilters === 1 ? "" : "s"} applied`}
            </span>
          </div>

          {error ? null : <SpoolPendingBanner spool={lastPage?.spool_pending} />}

          <ResultsTable
            mode="filters"
            items={rows}
            total={total}
            isLoading={audit.isLoading}
            isFetchingMore={audit.isFetchingNextPage}
            hasNextPage={audit.hasNextPage}
            onLoadMore={() => void audit.fetchNextPage()}
            error={error}
            onRetry={() => audit.refetch()}
            onExport={onExport}
            descriptionOverride={`Showing ${rows.length} of ${total} matching events.`}
            emptyTitle={workspaceId == null ? "No workspace selected" : "No audit events"}
            emptyDescription={
              workspaceId == null
                ? "Choose a workspace to view its audit events."
                : "No events matched these filters. Widen the time range or reset filters."
            }
          />
        </CardBody>
      </Card>
    </PageLayout>
  );
}

function exportAsCSV(items: AuditEntry[]) {
  if (items.length === 0) return;

  const headers = [
    "ID",
    "Timestamp",
    "Dataset",
    "Category",
    "Action",
    "Operation",
    "Status",
    "Severity",
    "Actor Type",
    "Actor ID",
    "Actor Name",
    "Workspace ID",
    "MCP",
    "Tool",
    "Object",
    "Duration (ms)",
    "IP Address",
    "Summary",
    "Reason",
  ];

  const rows = items.map((item) => [
    item.id,
    new Date(item.ts * 1000).toISOString(),
    item.dataset,
    item.category,
    item.action,
    item.operation,
    item.status,
    item.severity,
    item.actor_type,
    item.actor_id || "",
    item.actor_name || "",
    item.workspace_id ?? "",
    item.mcp_name || "",
    item.tool || "",
    item.object_name || "",
    item.duration_ms ?? "",
    item.ip || "",
    item.summary,
    item.reason || "",
  ]);

  const csv = [
    headers.join(","),
    ...rows.map((row) =>
      row
        .map((cell) => {
          const s = String(cell).replace(/"/g, '""');
          return s.includes(",") || s.includes('"') || s.includes("\n") ? `"${s}"` : s;
        })
        .join(","),
    ),
  ].join("\n");

  downloadFile(csv, `audit-logs-${Date.now()}.csv`, "text/csv");
}

function exportAsJSON(items: AuditEntry[]) {
  if (items.length === 0) return;
  const json = JSON.stringify(items, null, 2);
  downloadFile(json, `audit-logs-${Date.now()}.json`, "application/json");
}

function downloadFile(content: string, filename: string, mimeType: string) {
  const blob = new Blob([content], { type: mimeType });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(url);
}
