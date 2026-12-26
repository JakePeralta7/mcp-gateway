import { Badge } from "@ui/ui/Badge";
import { Button } from "@ui/ui/Button";
import { Dialog } from "@ui/ui/Dialog";
import { EmptyState } from "@ui/ui/EmptyState";
import { ApiErrorView } from "@ui/ui/ErrorState";
import { Input } from "@ui/ui/FormField";
import { Loading } from "@ui/ui/LoadingSpinner";
import { Check, ChevronDown, ChevronRight, Copy, RefreshCw, Search, Wrench } from "lucide-react";
import { type ComponentProps, useEffect, useState } from "react";
import { useMcpToolSchema, useMcpTools } from "../../api/hooks";
import type { McpOut, McpToolOut } from "../../api/types";
import { countLabel } from "../../lib/format";

type BadgeVariant = ComponentProps<typeof Badge>["variant"];

const CLASS_BADGES: Record<string, { variant: BadgeVariant; label: string }> = {
  read: { variant: "success", label: "read class" },
  write: { variant: "warning", label: "write class" },
  destructive: { variant: "danger", label: "destructive class" },
};

const STATUS_VARIANTS: Record<string, BadgeVariant> = {
  connected: "success",
  connecting: "warning",
  failed: "danger",
  error: "danger",
};

function useDebouncedValue<T>(value: T, delayMs: number): T {
  const [debounced, setDebounced] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setDebounced(value), delayMs);
    return () => clearTimeout(timer);
  }, [value, delayMs]);
  return debounced;
}

/**
 * Admin-only tool inventory for one configured MCP: the full downstream tool
 * surface (name, class, hints, bounded description, optional bounded input
 * schema), distinct from the grant-filtered agent preview. Mounted only while
 * open so no inventory request is made for a closed dialog.
 */
export function McpToolsDialog({ mcp, onClose }: { mcp: McpOut; onClose: () => void }) {
  const [search, setSearch] = useState("");
  const debouncedSearch = useDebouncedValue(search.trim(), 300);
  const tools = useMcpTools(mcp.id, { tool: debouncedSearch });

  const pages = tools.data?.pages ?? [];
  const first = pages[0];
  const rows = pages.flatMap((page) => page.tools);
  const total = first?.total ?? 0;
  const connected = first?.connected ?? false;
  const status = first?.status ?? "unknown";

  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
      title={`${mcp.name} tools`}
      description="Full tool surface of this MCP. Agent previews show only granted tools, filtered by policy."
      maxWidth="max-w-3xl"
      footer={
        <Button type="button" variant="secondary" size="sm" onClick={onClose}>
          Close
        </Button>
      }
    >
      {tools.isLoading ? (
        <Loading label="Loading tools…" />
      ) : tools.isError ? (
        <ApiErrorView
          error={tools.error}
          title="Could not load tools"
          onRetry={() => {
            void tools.refetch();
          }}
        />
      ) : first && !connected ? (
        <div className="space-y-3 rounded-md border border-border-default bg-bg-muted p-3">
          <div className="flex flex-wrap items-center gap-2">
            <Badge variant={STATUS_VARIANTS[status] ?? "neutral"}>{status}</Badge>
            <span className="text-sm font-medium text-fg">This MCP is not connected.</span>
          </div>
          <p className="text-sm text-fg-muted">
            {first.reason ??
              "No running handle is available on this replica, so its tool surface cannot be read."}
          </p>
          <Button
            variant="secondary"
            size="sm"
            onClick={() => {
              void tools.refetch();
            }}
            loading={tools.isFetching}
          >
            <RefreshCw className="h-4 w-4" />
            Retry
          </Button>
        </div>
      ) : (
        <div className="flex flex-col gap-3">
          <div className="flex flex-wrap items-center gap-2">
            <Badge variant={STATUS_VARIANTS[status] ?? "neutral"}>{status}</Badge>
            <Badge variant="neutral">{countLabel(total, "tool")}</Badge>
            <span className="text-xs text-fg-muted">
              Classes come from the tool annotations: readOnlyHint, destructiveHint, otherwise
              write.
            </span>
          </div>

          <div>
            <label
              htmlFor="mcp-tools-search"
              className="mb-1 block text-xs font-medium uppercase tracking-wide text-fg-muted"
            >
              Filter by exact tool name
            </label>
            <div className="relative">
              <Search
                aria-hidden="true"
                className="pointer-events-none absolute left-2.5 top-1/2 h-4 w-4 -translate-y-1/2 text-fg-muted"
              />
              <Input
                id="mcp-tools-search"
                value={search}
                onChange={(event) => setSearch(event.target.value)}
                placeholder="e.g. create_issue"
                className="pl-8 font-mono"
                autoComplete="off"
                onKeyDown={(event) => {
                  // The dialog may be mounted inside the policy form: Enter in
                  // the filter must not submit the policy.
                  if (event.key === "Enter") event.preventDefault();
                }}
              />
            </div>
          </div>

          {rows.length === 0 ? (
            debouncedSearch ? (
              <div className="rounded-md border border-dashed border-border-default px-3 py-6 text-center">
                <p className="text-sm text-fg-muted">
                  No tool named <span className="font-mono">{debouncedSearch}</span> on this MCP.
                </p>
                <Button type="button" variant="ghost" size="sm" onClick={() => setSearch("")}>
                  Clear filter
                </Button>
              </div>
            ) : (
              <EmptyState
                icon={<Wrench className="h-8 w-8" />}
                title="No tools reported"
                description="The MCP is connected but reported an empty tool list."
              />
            )
          ) : (
            <ul aria-label="MCP tools" className="flex max-h-120 flex-col gap-2 overflow-y-auto">
              {rows.map((tool) => (
                <li key={tool.name}>
                  <ToolRow mcpId={mcp.id} tool={tool} />
                </li>
              ))}
            </ul>
          )}

          {tools.hasNextPage ? (
            <Button
              variant="secondary"
              size="sm"
              onClick={() => {
                void tools.fetchNextPage();
              }}
              loading={tools.isFetchingNextPage}
            >
              Load more ({countLabel(rows.length, "tool")} of {total})
            </Button>
          ) : null}
        </div>
      )}
    </Dialog>
  );
}

function ToolClassBadge({ toolClass }: { toolClass: string }) {
  const known = CLASS_BADGES[toolClass];
  return <Badge variant={known?.variant ?? "neutral"}>{known?.label ?? toolClass}</Badge>;
}

const HINT_CHIPS: Array<{
  key: "read_only_hint" | "destructive_hint" | "idempotent_hint" | "open_world_hint";
  label: string;
  title: string;
}> = [
  { key: "read_only_hint", label: "read-only", title: "readOnlyHint" },
  { key: "destructive_hint", label: "destructive", title: "destructiveHint" },
  { key: "idempotent_hint", label: "idempotent", title: "idempotentHint" },
  { key: "open_world_hint", label: "open-world", title: "openWorldHint" },
];

function HintChips({ tool }: { tool: McpToolOut }) {
  // An explicit false is meaningful ("not read-only"), not the same as an
  // unset hint: render both states as text so nothing is colour- or
  // absence-only.
  const chips = HINT_CHIPS.flatMap(({ key, label, title }) => {
    const value = tool[key];
    if (value === null || value === undefined) return [];
    return [{ label: value ? label : `not ${label}`, title: `${title}: ${value}` }];
  });
  if (chips.length === 0) {
    return <p className="mt-1 text-xs text-fg-faint">No hint annotations.</p>;
  }
  return (
    <div className="mt-1 flex flex-wrap gap-1">
      {chips.map((chip) => (
        <Badge key={chip.label} variant="neutral" title={chip.title}>
          {chip.label}
        </Badge>
      ))}
    </div>
  );
}

function ToolRow({ mcpId, tool }: { mcpId: number; tool: McpToolOut }) {
  const [descriptionExpanded, setDescriptionExpanded] = useState(false);
  const [schemaOpen, setSchemaOpen] = useState(false);
  const description = tool.description ?? "";
  const canExpandDescription = description.length > 180;

  return (
    <div className="rounded-md border border-border-default bg-bg-muted p-3">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0">
          <code className="break-all font-mono text-sm text-fg">{tool.name}</code>
          {tool.title ? <p className="text-xs text-fg-muted">{tool.title}</p> : null}
        </div>
        <ToolClassBadge toolClass={tool.tool_class} />
      </div>
      <HintChips tool={tool} />

      {description ? (
        <div className="mt-2">
          <p
            className={`whitespace-pre-wrap break-words text-sm text-fg-muted ${
              descriptionExpanded ? "" : "line-clamp-2"
            }`}
          >
            {description}
          </p>
          {canExpandDescription ? (
            <Button
              variant="ghost"
              size="sm"
              onClick={() => setDescriptionExpanded((value) => !value)}
            >
              {descriptionExpanded ? "Show less" : "Show more"}
            </Button>
          ) : null}
        </div>
      ) : null}

      <div className="mt-2">
        <Button
          variant="ghost"
          size="sm"
          aria-expanded={schemaOpen}
          aria-label={`${schemaOpen ? "Hide" : "View"} input schema for ${tool.name}`}
          onClick={() => setSchemaOpen((value) => !value)}
        >
          {schemaOpen ? <ChevronDown className="h-4 w-4" /> : <ChevronRight className="h-4 w-4" />}
          {schemaOpen ? "Hide schema" : "View schema"}
        </Button>
        {schemaOpen ? <ToolSchemaView mcpId={mcpId} toolName={tool.name} /> : null}
      </div>
    </div>
  );
}

function ToolSchemaView({ mcpId, toolName }: { mcpId: number; toolName: string }) {
  const schema = useMcpToolSchema(mcpId, toolName);
  const [copied, setCopied] = useState(false);

  if (schema.isLoading) {
    return <p className="mt-2 text-sm text-fg-muted">Loading input schema…</p>;
  }
  if (schema.isError) {
    return (
      <div className="mt-2">
        <ApiErrorView
          error={schema.error}
          title="Could not load input schema"
          onRetry={() => {
            void schema.refetch();
          }}
        />
      </div>
    );
  }

  const item = schema.data?.tools.find((tool) => tool.name === toolName) ?? schema.data?.tools[0];
  if (!item || item.input_schema == null) {
    return (
      <p className="mt-2 text-sm text-fg-muted">
        {item?.input_schema_truncated
          ? "The input schema was too large or not serializable and was not returned."
          : "This tool declares no input schema."}
      </p>
    );
  }

  const text = JSON.stringify(item.input_schema, null, 2);
  const copy = async () => {
    await navigator.clipboard.writeText(text);
    setCopied(true);
    setTimeout(() => setCopied(false), 1500);
  };

  return (
    <div className="mt-2">
      <div className="mb-1 flex flex-wrap items-center justify-between gap-2">
        <span className="text-xs text-fg-muted">
          {countLabel(item.input_schema_bytes ?? text.length, "byte")}
          {item.input_schema_truncated ? " · truncated" : ""}
        </span>
        <Button
          variant="ghost"
          size="sm"
          aria-label={`Copy input schema for ${toolName}`}
          onClick={() => {
            void copy();
          }}
        >
          {copied ? <Check className="h-4 w-4" /> : <Copy className="h-4 w-4" />}
          {copied ? "Copied" : "Copy"}
        </Button>
      </div>
      {item.input_schema_truncated ? (
        <p className="mb-1 text-xs text-warning-700">
          Schema truncated to fit the response budget; the JSON below is incomplete.
        </p>
      ) : null}
      <fieldset className="min-w-0">
        <legend className="sr-only">Input schema for {toolName}</legend>
        <pre className="max-h-80 overflow-auto whitespace-pre-wrap break-words rounded border border-border-default bg-bg-inset p-2 font-mono text-xs leading-relaxed text-fg-muted">
          {text}
        </pre>
      </fieldset>
    </div>
  );
}
