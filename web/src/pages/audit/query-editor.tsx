import type { Monaco, OnMount } from "@monaco-editor/react";
import Editor from "@monaco-editor/react";
import { useQuery } from "@tanstack/react-query";
import { Button } from "@ui/ui/Button";
import { Card, CardBody, CardHeader } from "@ui/ui/Card";
import { ConfirmDialog } from "@ui/ui/ConfirmDialog";
import { CopyButton } from "@ui/ui/CopyButton";
import { Dialog } from "@ui/ui/Dialog";
import { ApiErrorView } from "@ui/ui/ErrorState";
import { Field, Input } from "@ui/ui/FormField";
import { Menu, MenuContent, MenuItem, MenuTrigger } from "@ui/ui/Menu";
import {
  Calendar,
  Clock,
  Database,
  Maximize2,
  Minimize2,
  Pencil,
  Play,
  Save,
  Settings2,
  Trash2,
} from "lucide-react";
import { useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import { getAuditColumns } from "../../api/endpoints";
import { QUERY_KEYS } from "../../api/query-keys";
import { useIsDark } from "../../contexts/theme";
import {
  applyTimeBounds,
  parseTimeBounds,
  stripLimitOffset,
  TIME_RANGES,
  type TimeRangeValue,
} from "../../lib/audit-range";
import { isDefaultSavedQuery, useSavedQueries } from "./saved-queries";

// Format a datetime-local value for display.
function formatDateTimeLocal(iso: string): string {
  try {
    const d = new Date(iso);
    return d.toLocaleDateString(undefined, {
      month: "short",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    });
  } catch {
    return iso;
  }
}

// Inverse of the datetime-local parse above: epoch seconds -> input value.
function epochToLocalInput(epochSeconds: number): string {
  const d = new Date(epochSeconds * 1000);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

export function QueryEditor({
  query,
  onQueryChange,
  onExecute,
  isLoading,
  preset,
  onPresetChange,
  onCustomRangeChange,
  onApplySavedQuery,
}: {
  query: string;
  onQueryChange: (query: string) => void;
  onExecute: (query?: string) => void;
  isLoading: boolean;
  preset: TimeRangeValue;
  onPresetChange: (value: TimeRangeValue) => void;
  // Custom-range apply: writes range=custom + the bounded query to the URL
  // and executes it (the page owns both).
  onCustomRangeChange: (nextQuery: string) => void;
  // Saved-query apply: writes the saved text to the URL without executing.
  onApplySavedQuery: (query: string) => void;
}) {
  const dark = useIsDark();
  const editorRef = useRef<Parameters<OnMount>[0] | null>(null);
  const monacoRef = useRef<Monaco | null>(null);
  // Monaco captures this command once at mount; keep the latest callback and
  // pass the live editor value so the shortcut never executes a stale query.
  const onExecuteRef = useRef(onExecute);
  onExecuteRef.current = onExecute;
  const { queries, saveQuery, deleteQuery, renameQuery } = useSavedQueries();

  const [saveOpen, setSaveOpen] = useState(false);
  const [manageOpen, setManageOpen] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const [saveName, setSaveName] = useState("");
  const [deleting, setDeleting] = useState<{ id: string; name: string } | null>(null);
  const [renaming, setRenaming] = useState<{ id: string; name: string } | null>(null);

  // Time range picker dialog state (Grafana-style: single dialog with presets + custom)
  const [rangePickerOpen, setRangePickerOpen] = useState(false);
  const [customFrom, setCustomFrom] = useState("");
  const [customTo, setCustomTo] = useState("");
  const [savedCustomFrom, setSavedCustomFrom] = useState("");
  const [savedCustomTo, setSavedCustomTo] = useState("");

  // Parse datetime-local value (YYYY-MM-DDTHH:mm) to epoch seconds
  const parseDateTimeLocal = (value: string): number | null => {
    if (!value) return null;
    const parsed = Date.parse(value);
    if (Number.isNaN(parsed)) return null;
    return Math.floor(parsed / 1000);
  };

  // Get current range display label
  const rangeLabel = useMemo(() => {
    if (preset === "custom") {
      if (savedCustomFrom) {
        const from = formatDateTimeLocal(savedCustomFrom);
        const to = savedCustomTo ? formatDateTimeLocal(savedCustomTo) : "now";
        return `Custom: ${from} – ${to}`;
      }
      // Deep-linked / restored custom range: label from the query's own
      // ts bounds instead of in-session picker state.
      const bounds = parseTimeBounds(query);
      if (bounds.from != null || bounds.to != null) {
        const from =
          bounds.from != null ? formatDateTimeLocal(epochToLocalInput(bounds.from)) : "…";
        const to = bounds.to != null ? formatDateTimeLocal(epochToLocalInput(bounds.to)) : "now";
        return `Custom: ${from} – ${to}`;
      }
    }
    const range = TIME_RANGES.find((r) => r.value === preset);
    return range?.label ?? "Last 24 hours";
  }, [preset, savedCustomFrom, savedCustomTo, query]);

  // Apply a preset range (runs query immediately)
  const handlePresetApply = (value: TimeRangeValue) => {
    if (value === "custom") return;
    onPresetChange(value);
    setRangePickerOpen(false);
  };

  // Apply custom range from dialog
  const handleCustomApply = () => {
    const fromSec = parseDateTimeLocal(customFrom);
    const toSec = parseDateTimeLocal(customTo);

    const currentQuery = editorRef.current?.getValue() ?? query;
    // Strip any existing LIMIT/OFFSET before applying time bounds
    const sanitizedQuery = stripLimitOffset(currentQuery);
    const nextQuery = applyTimeBounds(sanitizedQuery, {
      from: fromSec ?? undefined,
      to: toSec ?? undefined,
    });
    onCustomRangeChange(nextQuery);

    // Persist custom range for the picker label/prefill in this session.
    // A deep-linked custom range has no such state; the label and prefill
    // then derive the same values from the query's ts bounds (below).
    setSavedCustomFrom(customFrom);
    setSavedCustomTo(customTo);
    setRangePickerOpen(false);
    setCustomFrom("");
    setCustomTo("");
  };

  const handleCustomCancel = () => {
    setRangePickerOpen(false);
    setCustomFrom("");
    setCustomTo("");
  };

  // Open dialog with saved custom range prefilled
  const openRangePicker = () => {
    if (savedCustomFrom || savedCustomTo) {
      setCustomFrom(savedCustomFrom);
      setCustomTo(savedCustomTo);
    } else {
      const bounds = parseTimeBounds(query);
      setCustomFrom(bounds.from != null ? epochToLocalInput(bounds.from) : "");
      setCustomTo(bounds.to != null ? epochToLocalInput(bounds.to) : "");
    }
    setRangePickerOpen(true);
  };

  const handleEditorMount: OnMount = (editor, monaco) => {
    editorRef.current = editor;
    monacoRef.current = monaco;

    editor.addCommand(monaco.KeyMod.CtrlCmd | monaco.KeyCode.Enter, () => {
      onExecuteRef.current(editor.getValue());
    });
  };

  const handleSaveQuery = () => {
    const name = saveName.trim();
    if (!name || !query.trim()) return;
    saveQuery(name, query);
    setSaveName("");
    setSaveOpen(false);
    toast.success("Query saved", { description: name });
  };

  const handleSelectSaved = (savedQuery: string) => {
    // Strip any LIMIT/OFFSET from saved queries as a safety measure
    const sanitizedQuery = stripLimitOffset(savedQuery);
    onApplySavedQuery(sanitizedQuery);
    editorRef.current?.focus();
  };

  const insertAtCursor = (text: string) => {
    const editor = editorRef.current;
    const monaco = monacoRef.current;
    if (editor && monaco) {
      const position = editor.getPosition();
      if (position) {
        editor.executeEdits("schema-insert", [
          {
            range: new monaco.Range(
              position.lineNumber,
              position.column,
              position.lineNumber,
              position.column,
            ),
            text,
            forceMoveMarkers: true,
          },
        ]);
      }
      editor.focus();
      return;
    }
    onQueryChange(`${query} ${text}`);
  };

  const columnsQuery = useQuery({
    queryKey: QUERY_KEYS.auditColumns,
    queryFn: ({ signal }) => getAuditColumns(signal),
    staleTime: Infinity,
    retry: false,
  });

  const visibleQueries = queries.slice(0, 4);
  const moreQueries = queries.slice(4);

  return (
    <Card>
      <CardHeader
        title="SQL query"
        actions={
          <div className="flex flex-wrap items-center justify-end gap-2">
            {/* Time range button (Grafana-style) */}
            <Button
              variant="outline"
              size="sm"
              className="w-48 text-left justify-start gap-2"
              onClick={openRangePicker}
              aria-label={`Time range: ${rangeLabel}. Click to change.`}
            >
              <Calendar className="h-4 w-4 flex-shrink-0" aria-hidden="true" />
              <span className="truncate flex-1">{rangeLabel}</span>
              <Clock className="h-4 w-4 flex-shrink-0 opacity-50" aria-hidden="true" />
            </Button>

            <Button
              size="sm"
              variant="primary"
              onClick={() => onExecute()}
              loading={isLoading}
              title="Execute query (Ctrl/Cmd+Enter)"
            >
              <Play className="h-4 w-4" aria-hidden="true" />
              Run
            </Button>
            <Button
              size="sm"
              variant="secondary"
              onClick={() => setExpanded((value) => !value)}
              title={expanded ? "Collapse editor" : "Expand editor"}
              aria-label={expanded ? "Collapse SQL editor" : "Expand SQL editor"}
              aria-expanded={expanded}
            >
              {expanded ? (
                <Minimize2 className="h-4 w-4" aria-hidden="true" />
              ) : (
                <Maximize2 className="h-4 w-4" aria-hidden="true" />
              )}
            </Button>
            <CopyButton
              value={query}
              label="query"
              className="rounded-md border border-border-default px-2 py-1.5"
            />
            <Button
              size="sm"
              variant="secondary"
              onClick={() => setSaveOpen(true)}
              title="Save as query"
              aria-label="Save as query"
              disabled={!query.trim()}
            >
              <Save className="h-4 w-4" aria-hidden="true" />
            </Button>
            <Button
              size="sm"
              variant="secondary"
              onClick={() => setManageOpen(true)}
              title="Manage saved queries"
              aria-label="Manage saved queries"
            >
              <Settings2 className="h-4 w-4" aria-hidden="true" />
            </Button>
          </div>
        }
      />

      <CardBody className="space-y-3 p-0">
        <div className="border-b border-border-default">
          <Editor
            onMount={handleEditorMount}
            height={expanded ? "320px" : "120px"}
            language="sql"
            value={query}
            onChange={(value) => onQueryChange(value || "")}
            theme={dark ? "vs-dark" : "light"}
            aria-label="SQL query editor"
            options={{
              ariaLabel: "SQL query editor",
              minimap: { enabled: false },
              fontSize: 14,
              wordWrap: "on",
              scrollBeyondLastLine: false,
              formatOnPaste: true,
              autoClosingBrackets: "always",
              autoClosingQuotes: "always",
              lineNumbers: "on",
              folding: false,
              renderLineHighlight: "line",
            }}
          />
        </div>

        <div className="px-4 pb-1">
          <p className="mb-2 text-xs font-semibold uppercase tracking-wide text-fg-muted">
            Saved queries
          </p>
          <div className="flex flex-wrap items-center gap-1.5">
            {visibleQueries.map((saved) => {
              const active = saved.query.trim() === query.trim();
              return (
                <Button
                  key={saved.id}
                  size="sm"
                  variant={active ? "primary" : "secondary"}
                  onClick={() => handleSelectSaved(saved.query)}
                  title={`${saved.name} — ${saved.query}`}
                  aria-pressed={active}
                >
                  {saved.name}
                </Button>
              );
            })}
            {moreQueries.length > 0 ? (
              <Menu>
                <MenuTrigger asChild>
                  <Button size="sm" variant="ghost" title="More saved queries">
                    {moreQueries.length} more…
                  </Button>
                </MenuTrigger>
                <MenuContent align="start">
                  {moreQueries.map((saved) => (
                    <MenuItem key={saved.id} onSelect={() => handleSelectSaved(saved.query)}>
                      {saved.name}
                    </MenuItem>
                  ))}
                </MenuContent>
              </Menu>
            ) : null}
            {queries.length === 0 ? (
              <span className="text-xs text-fg-muted">No saved queries yet.</span>
            ) : null}
          </div>
        </div>

        <details className="border-t border-border-default px-4 py-3">
          <summary className="focus-ring cursor-pointer text-xs font-semibold uppercase tracking-wide text-fg-muted">
            <span className="inline-flex items-center gap-1.5">
              <Database className="h-3.5 w-3.5" aria-hidden="true" />
              Available columns
            </span>
          </summary>
          {columnsQuery.isLoading ? (
            <p className="mt-2 text-xs text-fg-muted">Loading columns…</p>
          ) : columnsQuery.isError ? (
            <ApiErrorView
              error={columnsQuery.error}
              title="Could not load column metadata"
              onRetry={() => columnsQuery.refetch()}
            />
          ) : (
            <div className="mt-2 flex flex-wrap gap-1.5">
              {(columnsQuery.data?.columns ?? []).map((column) => (
                <button
                  key={column.name}
                  type="button"
                  onClick={() => insertAtCursor(column.name)}
                  title={`${column.type} — ${column.description}`}
                  className="focus-ring rounded border border-border-default bg-bg-muted px-2 py-0.5 font-mono text-caption text-fg hover:border-border-strong"
                >
                  {column.name}
                </button>
              ))}
            </div>
          )}
        </details>
      </CardBody>

      <Dialog
        open={saveOpen}
        onOpenChange={setSaveOpen}
        title="Save query"
        description="Saved queries stay in this browser."
        footer={
          <>
            <Button variant="secondary" onClick={() => setSaveOpen(false)}>
              Cancel
            </Button>
            <Button onClick={handleSaveQuery} disabled={!saveName.trim()}>
              Save
            </Button>
          </>
        }
      >
        <form
          onSubmit={(event) => {
            event.preventDefault();
            handleSaveQuery();
          }}
        >
          <Field label="Query name" htmlFor="audit-save-name">
            <Input
              id="audit-save-name"
              autoFocus
              value={saveName}
              onChange={(event) => setSaveName(event.target.value)}
              placeholder="e.g. Denied tool calls"
            />
          </Field>
          <pre className="mt-3 max-h-32 overflow-auto rounded-md bg-bg-muted p-2 font-mono text-xs text-fg-muted">
            {query.slice(0, 300)}
          </pre>
        </form>
      </Dialog>

      <Dialog
        open={manageOpen}
        onOpenChange={setManageOpen}
        title="Saved queries"
        description="Rename or delete queries saved in this browser."
        maxWidth="max-w-xl"
        footer={
          <Button variant="secondary" onClick={() => setManageOpen(false)}>
            Done
          </Button>
        }
      >
        <ul className="divide-y divide-border-default">
          {queries.map((saved) => {
            const isDefault = isDefaultSavedQuery(saved.id);
            return (
              <li key={saved.id} className="flex items-center gap-2 py-2 first:pt-0 last:pb-0">
                <div className="min-w-0 flex-1">
                  <p className="truncate text-sm font-medium text-fg">{saved.name}</p>
                  <p className="truncate font-mono text-xs text-fg-muted">{saved.query}</p>
                </div>
                <Button
                  size="icon"
                  variant="ghost"
                  aria-label={`Rename ${saved.name}`}
                  title="Rename"
                  onClick={() => setRenaming({ id: saved.id, name: saved.name })}
                >
                  <Pencil className="h-4 w-4" aria-hidden="true" />
                </Button>
                <Button
                  size="icon"
                  variant="ghost"
                  aria-label={`Delete ${saved.name}`}
                  title={isDefault ? "Built-in queries cannot be deleted" : "Delete"}
                  disabled={isDefault}
                  onClick={() => setDeleting({ id: saved.id, name: saved.name })}
                >
                  <Trash2 className="h-4 w-4 text-danger-500" aria-hidden="true" />
                </Button>
              </li>
            );
          })}
        </ul>
      </Dialog>

      <ConfirmDialog
        open={!!deleting}
        onOpenChange={(open) => !open && setDeleting(null)}
        title="Delete saved query?"
        description={deleting ? `"${deleting.name}" will be removed from this browser.` : undefined}
        confirmLabel="Delete"
        onConfirm={() => {
          if (deleting) deleteQuery(deleting.id);
          setDeleting(null);
        }}
      />

      <Dialog
        open={!!renaming}
        onOpenChange={(open) => !open && setRenaming(null)}
        title="Rename saved query"
        footer={
          <>
            <Button variant="secondary" onClick={() => setRenaming(null)}>
              Cancel
            </Button>
            <Button
              onClick={() => {
                if (renaming && renaming.name.trim()) {
                  renameQuery(renaming.id, renaming.name.trim());
                  setRenaming(null);
                }
              }}
              disabled={!renaming?.name.trim()}
            >
              Save
            </Button>
          </>
        }
      >
        <Field label="Query name" htmlFor="audit-rename-name">
          <Input
            id="audit-rename-name"
            autoFocus
            value={renaming?.name ?? ""}
            onChange={(event) =>
              setRenaming((current) =>
                current ? { ...current, name: event.target.value } : current,
              )
            }
          />
        </Field>
      </Dialog>

      {/* Time Range Picker Dialog (Grafana-style: presets + custom) */}
      <Dialog
        open={rangePickerOpen}
        onOpenChange={setRangePickerOpen}
        title="Time range"
        description="Select a preset or define a custom range."
        maxWidth="max-w-md"
        footer={
          <Button variant="secondary" onClick={handleCustomCancel}>
            Cancel
          </Button>
        }
      >
        <div className="space-y-4">
          {/* Presets section */}
          <div>
            <p className="text-xs font-semibold uppercase tracking-wide text-fg-muted mb-2">
              Quick ranges
            </p>
            <div className="grid grid-cols-2 gap-2">
              {TIME_RANGES.filter((r) => r.value !== "custom").map((range) => (
                <Button
                  key={range.value}
                  variant={preset === range.value ? "primary" : "secondary"}
                  size="sm"
                  className="h-8 text-left justify-start"
                  onClick={() => handlePresetApply(range.value)}
                >
                  {range.label}
                </Button>
              ))}
            </div>
          </div>

          <div className="relative">
            <div className="absolute inset-0 flex items-center">
              <div className="w-full border-t border-border-default" />
            </div>
            <div className="relative flex justify-center text-xs uppercase tracking-wide text-fg-muted px-4">
              <span className="bg-bg-surface px-2">Custom range</span>
            </div>
          </div>

          {/* Custom range section */}
          <div className="space-y-3">
            <Field label="From (optional)" htmlFor="custom-from">
              <Input
                id="custom-from"
                type="datetime-local"
                value={customFrom}
                onChange={(e) => setCustomFrom(e.target.value)}
                step="60"
              />
            </Field>
            <Field label="To (optional)" htmlFor="custom-to">
              <Input
                id="custom-to"
                type="datetime-local"
                value={customTo}
                onChange={(e) => setCustomTo(e.target.value)}
                step="60"
              />
            </Field>
            <p className="text-xs text-fg-muted">
              Leave empty for no bound. Times are in your local timezone.
            </p>
            <Button className="w-full" onClick={handleCustomApply}>
              Apply custom range
            </Button>
          </div>
        </div>
      </Dialog>
    </Card>
  );
}
