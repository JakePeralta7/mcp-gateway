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
  const [preset, setPreset] = useState<TimeRangeValue>("24h");

  const [query, setQuery] = useState(() => buildBaseQuery(rangeBounds("24h", Date.now())));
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

  const runSql = useCallback(
    (q?: string | React.MouseEvent<HTMLButtonElement>) =>
      runSqlText(typeof q === "string" ? q : query),
    [runSqlText, query],
  );

  // Run the seeded query once as soon as the admin SQL editor is available, so
  // results (and field discovery) populate. The parent layout already spins
  // while `me` loads, so `isAdmin` is known at mount today; listing the real
  // deps keeps this correct (and single-shot via `didInit`) if that gate moves.
  const didInit = useRef(false);
  useEffect(() => {
    if (!isAdmin || didInit.current) return;
    didInit.current = true;
    runSqlText(query);
  }, [isAdmin, query, runSqlText]);

  // Field discovery clicks edit the SQL directly — no separate selection state.
  const handleSelectField = useCallback(
    (field: string, value: string) => {
      const next = toggleSqlCondition(query, field, value);
      setQuery(next);
      runSqlText(next);
    },
    [query, runSqlText],
  );

  const handlePresetChange = (value: TimeRangeValue) => {
    const anchor = Date.now();
    setPreset(value);
    // Update the ts bounds in the current query in place, preserving any
    // conditions the user added via the field palette.
    const next = applyTimeBounds(query, rangeBounds(value, anchor));
    setQuery(next);
    runSqlText(next);
  };

  const setPresetOnly = (value: TimeRangeValue) => {
    setPreset(value);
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
          onQueryChange={setQuery}
          onExecute={runSql}
          isLoading={sqlMutation.isPending}
          preset={preset}
          onPresetChange={handlePresetChange}
          onPresetOnlyChange={setPresetOnly}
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
  const [preset, setPreset] = useState<TimeRangeValue>("24h");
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
              onChange={(event) => setPreset(event.target.value as TimeRangeValue)}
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
