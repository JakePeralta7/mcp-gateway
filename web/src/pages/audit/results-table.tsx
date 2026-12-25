import { Link } from "@tanstack/react-router";
import { Badge } from "@ui/ui/Badge";
import { Button } from "@ui/ui/Button";
import { Card, CardBody, CardFooter, CardHeader } from "@ui/ui/Card";
import { EmptyState } from "@ui/ui/EmptyState";
import { Input } from "@ui/ui/FormField";
import { Loading } from "@ui/ui/LoadingSpinner";
import { ChevronDown, ChevronRight, ChevronUp, Download, Inbox, SearchX } from "lucide-react";
import { type ReactNode, useMemo, useState } from "react";
import type { AuditEntry } from "../../api/types";
import { AUDIT_STATUS_LABELS, formatDateTime, formatRelative, truncate } from "../../lib/format";

type SortKey = "ts" | "operation" | "status" | "actor_type";
type SortDirection = "asc" | "desc";

export function ResultsTable({
  items,
  total,
  isLoading,
  isFetchingMore,
  hasNextPage,
  onLoadMore,
  onExport,
  error,
  onRetry,
  emptyAction,
  emptyTitle,
  emptyDescription,
  descriptionOverride,
  mode,
}: {
  items: AuditEntry[];
  total: number;
  isLoading: boolean;
  isFetchingMore?: boolean;
  hasNextPage?: boolean;
  onLoadMore?: () => void;
  onExport: (format: "csv" | "json", rows: AuditEntry[]) => void;
  error?: string | null;
  onRetry?: () => void;
  emptyAction?: ReactNode;
  emptyTitle?: string;
  emptyDescription?: string;
  descriptionOverride?: string;
  mode: "filters" | "sql";
}) {
  const [sortKey, setSortKey] = useState<SortKey>("ts");
  const [sortDir, setSortDir] = useState<SortDirection>("desc");
  const [expandedId, setExpandedId] = useState<string | null>(null);
  const [searchTerm, setSearchTerm] = useState("");

  const sorted = useMemo(() => {
    let result = [...items];

    if (searchTerm) {
      const term = searchTerm.toLowerCase();
      result = result.filter((item) =>
        [
          item.operation,
          item.dataset,
          item.action,
          item.summary,
          item.actor_type,
          item.actor_name ?? "",
          item.actor_id ?? "",
          item.mcp_name ?? "",
          item.tool ?? "",
          item.object_name ?? "",
        ].some((value) => value.toLowerCase().includes(term)),
      );
    }

    result.sort((a, b) => {
      const aValue: string | number = a[sortKey] ?? "";
      const bValue: string | number = b[sortKey] ?? "";
      if (aValue < bValue) return sortDir === "asc" ? -1 : 1;
      if (aValue > bValue) return sortDir === "asc" ? 1 : -1;
      return 0;
    });

    return result;
  }, [items, sortKey, sortDir, searchTerm]);

  const toggleSort = (key: SortKey) => {
    if (sortKey === key) {
      setSortDir((current) => (current === "asc" ? "desc" : "asc"));
    } else {
      setSortKey(key);
      setSortDir("desc");
    }
  };

  const ariaSort = (key: SortKey): "ascending" | "descending" | "none" => {
    if (sortKey !== key) return "none";
    return sortDir === "asc" ? "ascending" : "descending";
  };

  const description = searchTerm
    ? `${sorted.length} of ${items.length} loaded rows match “${searchTerm}”`
    : descriptionOverride
      ? descriptionOverride
      : mode === "sql"
        ? `${items.length} row${items.length === 1 ? "" : "s"} returned`
        : `${items.length} of ${total} matching event${total === 1 ? "" : "s"} loaded`;

  return (
    <Card>
      <CardHeader
        title="Results"
        description={description}
        actions={
          <div className="flex gap-2">
            <Button
              size="sm"
              variant="secondary"
              onClick={() => onExport("csv", sorted)}
              disabled={sorted.length === 0}
              title={`Export ${sorted.length} rows as CSV`}
              aria-label={`Export ${sorted.length} rows as CSV`}
            >
              <Download className="h-4 w-4" aria-hidden="true" />
              CSV
            </Button>
            <Button
              size="sm"
              variant="secondary"
              onClick={() => onExport("json", sorted)}
              disabled={sorted.length === 0}
              title={`Export ${sorted.length} rows as JSON`}
              aria-label={`Export ${sorted.length} rows as JSON`}
            >
              <Download className="h-4 w-4" aria-hidden="true" />
              JSON
            </Button>
          </div>
        }
      >
        <div className="mt-3">
          <label htmlFor="audit-result-search" className="sr-only">
            Search loaded results
          </label>
          <Input
            id="audit-result-search"
            type="search"
            placeholder="Search loaded results…"
            value={searchTerm}
            onChange={(event) => setSearchTerm(event.target.value)}
          />
        </div>
      </CardHeader>

      <CardBody className="max-h-160 overflow-auto p-0">
        {error ? (
          <div role="alert" className="flex flex-col items-start gap-2 px-5 py-8">
            <p className="text-sm font-medium text-danger-700">Could not load audit results</p>
            <p className="break-words text-sm text-fg-muted">{error}</p>
            {onRetry ? (
              <Button size="sm" variant="secondary" onClick={onRetry}>
                Try again
              </Button>
            ) : null}
          </div>
        ) : isLoading ? (
          <Loading label="Loading audit events…" />
        ) : sorted.length === 0 ? (
          <EmptyState
            icon={
              items.length === 0 ? (
                <Inbox className="h-8 w-8" aria-hidden="true" />
              ) : (
                <SearchX className="h-8 w-8" aria-hidden="true" />
              )
            }
            title={
              items.length === 0
                ? (emptyTitle ?? "No events match these filters")
                : "No rows match your search"
            }
            description={
              items.length === 0
                ? (emptyDescription ?? "Try widening the time range or clearing filters.")
                : "Clear the search box to see all loaded rows."
            }
            action={items.length === 0 ? emptyAction : undefined}
          />
        ) : (
          <table className="w-full text-sm">
            <caption className="sr-only">
              Audit log results, currently sorted by {sortKey} {sortDir}ending
            </caption>
            <thead className="sticky top-0 z-sticky border-b border-border-default bg-bg-muted text-left text-xs uppercase tracking-wide text-fg-muted">
              <tr>
                <th scope="col" className="w-10 px-2 py-2">
                  <span className="sr-only">Details</span>
                </th>
                <th scope="col" aria-sort={ariaSort("ts")} className="px-3 py-2">
                  <button
                    type="button"
                    onClick={() => toggleSort("ts")}
                    className="focus-ring group flex items-center gap-1 rounded hover:text-fg"
                  >
                    Time
                    <SortIcon active={sortKey === "ts"} direction={sortDir} />
                  </button>
                </th>
                <th scope="col" aria-sort={ariaSort("operation")} className="px-3 py-2">
                  <button
                    type="button"
                    onClick={() => toggleSort("operation")}
                    className="focus-ring group flex items-center gap-1 rounded hover:text-fg"
                  >
                    Operation
                    <SortIcon active={sortKey === "operation"} direction={sortDir} />
                  </button>
                </th>
                <th scope="col" aria-sort={ariaSort("status")} className="px-3 py-2">
                  <button
                    type="button"
                    onClick={() => toggleSort("status")}
                    className="focus-ring group flex items-center gap-1 rounded hover:text-fg"
                  >
                    Status
                    <SortIcon active={sortKey === "status"} direction={sortDir} />
                  </button>
                </th>
                <th scope="col" aria-sort={ariaSort("actor_type")} className="px-3 py-2">
                  <button
                    type="button"
                    onClick={() => toggleSort("actor_type")}
                    className="focus-ring group flex items-center gap-1 rounded hover:text-fg"
                  >
                    Actor
                    <SortIcon active={sortKey === "actor_type"} direction={sortDir} />
                  </button>
                </th>
                <th scope="col" className="hidden px-3 py-2 lg:table-cell">
                  Summary
                </th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border-default">
              {sorted.map((entry) => {
                const isExpanded = expandedId === entry.id;
                const detailId = `audit-detail-${entry.id}`;
                const statusMeta = AUDIT_STATUS_LABELS[entry.status] ?? {
                  label: entry.status,
                  tone: "neutral" as const,
                };
                const absoluteTime = new Date(entry.ts * 1000).toISOString();

                return (
                  <FragmentRow
                    key={entry.id}
                    entry={entry}
                    isExpanded={isExpanded}
                    detailId={detailId}
                    statusMeta={statusMeta}
                    absoluteTime={absoluteTime}
                    onToggle={() => setExpandedId(isExpanded ? null : entry.id)}
                  />
                );
              })}
            </tbody>
          </table>
        )}
      </CardBody>

      {!isLoading && !error && items.length > 0 ? (
        <CardFooter className="flex items-center justify-between gap-3">
          <p className="text-xs text-fg-muted">
            Showing {items.length} of {total} {mode === "sql" ? "returned" : "matching"} rows
          </p>
          {hasNextPage && onLoadMore ? (
            <Button size="sm" variant="secondary" onClick={onLoadMore} loading={isFetchingMore}>
              Load more
            </Button>
          ) : null}
        </CardFooter>
      ) : null}
    </Card>
  );
}

function FragmentRow({
  entry,
  isExpanded,
  detailId,
  statusMeta,
  absoluteTime,
  onToggle,
}: {
  entry: AuditEntry;
  isExpanded: boolean;
  detailId: string;
  statusMeta: { label: string; tone: "success" | "danger" | "warning" | "neutral" };
  absoluteTime: string;
  onToggle: () => void;
}) {
  return (
    <>
      <tr
        onClick={onToggle}
        className="cursor-pointer transition-colors hover:bg-bg-muted/40"
        data-state={isExpanded ? "open" : "closed"}
      >
        <td className="px-2 py-2 align-top">
          <button
            type="button"
            className="focus-ring flex h-7 w-7 items-center justify-center rounded text-fg-muted hover:bg-bg-muted hover:text-fg"
            aria-label={`${isExpanded ? "Collapse" : "Expand"} details for ${entry.operation}`}
            aria-expanded={isExpanded}
            aria-controls={detailId}
            onClick={(event) => {
              event.stopPropagation();
              onToggle();
            }}
          >
            {isExpanded ? (
              <ChevronDown className="h-4 w-4" aria-hidden="true" />
            ) : (
              <ChevronRight className="h-4 w-4" aria-hidden="true" />
            )}
          </button>
        </td>
        <td className="whitespace-nowrap px-3 py-2 align-top font-mono text-xs text-fg-muted">
          <span title={formatDateTime(absoluteTime)}>{formatRelative(entry.ts)}</span>
        </td>
        <td className="px-3 py-2 align-top font-mono text-xs text-fg">
          {truncate(entry.operation, 28)}
        </td>
        <td className="px-3 py-2 align-top">
          <Badge variant={statusMeta.tone} className="text-xs">
            {statusMeta.label}
          </Badge>
        </td>
        <td className="px-3 py-2 align-top text-xs text-fg-muted">
          <span className="block">{entry.actor_type}</span>
          {entry.actor_id ? (
            <span className="block max-w-48 truncate font-mono text-caption text-fg-faint">
              {entry.actor_id}
            </span>
          ) : null}
        </td>
        <td className="hidden max-w-md px-3 py-2 align-top text-xs text-fg lg:table-cell">
          <span className="line-clamp-2" title={entry.summary}>
            {entry.summary}
          </span>
        </td>
      </tr>
      {isExpanded ? (
        <tr id={detailId} className="bg-bg-inset">
          <td colSpan={6} className="px-4 py-4">
            <ExpandedRow entry={entry} absoluteTime={absoluteTime} />
          </td>
        </tr>
      ) : null}
    </>
  );
}

function SortIcon({ active, direction }: { active: boolean; direction: SortDirection }) {
  if (!active) {
    return (
      <span aria-hidden="true" className="text-fg-subtle opacity-0 group-hover:opacity-100">
        ⇅
      </span>
    );
  }
  return direction === "asc" ? (
    <ChevronUp className="h-4 w-4" aria-hidden="true" />
  ) : (
    <ChevronDown className="h-4 w-4" aria-hidden="true" />
  );
}

function ExpandedRow({ entry, absoluteTime }: { entry: AuditEntry; absoluteTime: string }) {
  const fields: { label: string; value: ReactNode; mono?: boolean }[] = [
    { label: "Timestamp", value: formatDateTime(absoluteTime), mono: true },
    { label: "Dataset", value: entry.dataset || "—", mono: true },
    { label: "Action", value: entry.action || "—" },
    { label: "Operation", value: entry.operation, mono: true },
    { label: "Status", value: entry.status },
    { label: "Severity", value: entry.severity || "—" },
    ...(entry.actor_name ? [{ label: "Actor name", value: entry.actor_name }] : []),
    ...(entry.actor_id ? [{ label: "Actor ID", value: entry.actor_id, mono: true }] : []),
    ...(entry.object_type
      ? [
          {
            label: "Object",
            value: entry.object_name
              ? `${entry.object_type}: ${entry.object_name}`
              : entry.object_type,
          },
        ]
      : []),
    ...(entry.mcp_name
      ? [
          {
            label: "MCP",
            value: (
              <Link
                to="/mcps/configured"
                search={{ q: entry.mcp_name }}
                className="text-accent-600 underline underline-offset-2"
              >
                {entry.mcp_name}
              </Link>
            ),
          },
        ]
      : []),
    ...(entry.tool ? [{ label: "Tool", value: entry.tool, mono: true }] : []),
    ...(entry.duration_ms != null
      ? [{ label: "Duration", value: `${entry.duration_ms} ms`, mono: true }]
      : []),
    ...(entry.workspace_id != null
      ? [{ label: "Workspace ID", value: entry.workspace_id, mono: true }]
      : []),
    ...(entry.ip ? [{ label: "IP address", value: entry.ip, mono: true }] : []),
    ...(entry.reason ? [{ label: "Reason", value: entry.reason, mono: true }] : []),
  ];

  return (
    <div className="space-y-4">
      <div>
        <p className="text-xs font-semibold uppercase tracking-wide text-fg-muted">Summary</p>
        <p className="mt-1 text-sm text-fg">{entry.summary}</p>
      </div>

      <dl className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
        {fields.map((field) => (
          <div key={field.label}>
            <dt className="text-xs font-semibold uppercase tracking-wide text-fg-muted">
              {field.label}
            </dt>
            <dd className={`mt-1 break-all text-sm text-fg ${field.mono ? "font-mono" : ""}`}>
              {field.value}
            </dd>
          </div>
        ))}
      </dl>

      {entry.details && Object.keys(entry.details).length > 0 ? (
        <div>
          <p className="mb-2 text-xs font-semibold uppercase tracking-wide text-fg-muted">
            Details JSON
          </p>
          <pre className="max-h-80 overflow-auto rounded-md border border-border-default bg-bg-surface px-3 py-2 font-mono text-xs text-fg-muted">
            {JSON.stringify(entry.details, null, 2)}
          </pre>
        </div>
      ) : null}

      {entry.user_agent ? (
        <div>
          <p className="text-xs font-semibold uppercase tracking-wide text-fg-muted">User agent</p>
          <p className="mt-1 break-all font-mono text-xs text-fg-muted">{entry.user_agent}</p>
        </div>
      ) : null}
    </div>
  );
}
