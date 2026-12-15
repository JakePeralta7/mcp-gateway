import { useNavigate, useSearch } from "@tanstack/react-router";
import { PageLayout } from "@ui/layout/PageLayout";
import { Button } from "@ui/ui/Button";
import { Card, CardBody } from "@ui/ui/Card";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useAuditQuery, useUserAudit, useWorkspaceRole } from "../../api/hooks";
import type { AuditEntry } from "../../api/types";
import { useWorkspace } from "../../contexts/workspace-context";
import { countLabel, errorDetail } from "../../lib/utils";
import {
  applyTimeBounds,
  buildBaseQuery,
  normalizeQueryRows,
  rangeBounds,
  stripLimitOffset,
  TIME_RANGES,
  type TimeRangeValue,
  toggleSqlCondition,
} from "./audit-range";
import { FieldDiscovery } from "./filter-sidebar";
import { QueryEditor } from "./query-editor";
import { ResultsTable } from "./results-table";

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
  const [sqlExecuted, setSqlExecuted] = useState(false);
  const [visibleCount, setVisibleCount] = useState(100);

  const sqlMutation = useAuditQuery();

  const runSqlText = useCallback(
    (text: string) => {
      const trimmed = text.trim();
      if (!trimmed) return;
      setSqlError(null);
      // Strip LIMIT/OFFSET as a safety measure for user-saved queries
      const safeQuery = stripLimitOffset(trimmed);
      sqlMutation.mutate(safeQuery, {
        onSuccess: (response) => {
          setSqlRows(normalizeQueryRows(response.rows ?? []));
          setVisibleCount(100);
          setSqlExecuted(true);
        },
        onError: (err) => {
          setSqlRows([]);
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
    return (
      <UserAuditView
        workspaceId={workspace?.id}
        workspaceName={workspace?.name}
        onExport={handleExport}
      />
    );
  }

  return (
    <PageLayout
      title="Audit Logs"
      subtitle="Explore tool calls and admin actions with SQL"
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

function UserAuditView({
  workspaceId,
  workspaceName,
  onExport,
}: {
  workspaceId: number | undefined;
  workspaceName: string | undefined;
  onExport: (format: "csv" | "json", rows: AuditEntry[]) => void;
}) {
  const navigate = useNavigate();
  const search = useSearch({ from: "/protected/audit" });
  const preset: TimeRangeValue = search.range ?? "24h";
  const bounds = useMemo(() => rangeBounds(preset), [preset]);
  const audit = useUserAudit(
    {
      workspace_id: workspaceId ?? 0,
      ts_from: bounds.from,
      ts_to: bounds.to,
      limit: 100,
      offset: 0,
    },
    workspaceId != null,
  );
  const rows = audit.data?.items ?? [];

  return (
    <PageLayout
      title="Audit Logs"
      subtitle={
        workspaceName
          ? `Read-only audit events for ${workspaceName}`
          : "Read-only audit events for this workspace"
      }
      maxWidth="xl"
    >
      <Card>
        <CardBody className="flex flex-col gap-4">
          <div className="flex items-center gap-2">
            <label htmlFor="user-audit-range" className="text-sm text-fg-muted">
              Time range
            </label>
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
              className="rounded-md border border-border-default bg-bg-surface px-2 py-1 text-sm text-fg"
            >
              {TIME_RANGES.map((range) => (
                <option key={range.value} value={range.value}>
                  {range.label}
                </option>
              ))}
            </select>
            <Button size="sm" variant="secondary" onClick={() => audit.refetch()}>
              Refresh
            </Button>
          </div>
          <ResultsTable
            mode="filters"
            items={rows}
            total={audit.data?.total ?? 0}
            isLoading={audit.isLoading}
            error={audit.error ? errorDetail(audit.error) : null}
            onRetry={() => audit.refetch()}
            onExport={onExport}
            descriptionOverride={`Showing up to 100 most recent events in this workspace.`}
            emptyTitle="No audit events"
            emptyDescription="No events matched this time range."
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
