import { Badge } from "@ui/ui/Badge";
import { Button } from "@ui/ui/Button";
import { Card, CardBody, CardHeader } from "@ui/ui/Card";
import { EmptyState } from "@ui/ui/EmptyState";
import { ApiErrorView } from "@ui/ui/ErrorState";
import { Input } from "@ui/ui/FormField";
import { Check, Pencil, Plus, SearchX, Trash2 } from "lucide-react";
import { useState } from "react";
import type { AdminCatalogEntryOut, McpCatalogEntryOut } from "../../api/types";
import { Icon } from "../../components/ui/icon";
import { formatDateTime } from "../../lib/format";
import { getMcpIcon } from "../../lib/mcp-icons";
import { CatalogEntryBadges, catalogMetadata, HighPrivilegeWarning } from "./catalog-entry-badges";

export function CatalogBrowser({
  entries,
  loading,
  error,
  onRetry,
  onSelectPreset,
  configuredKeys,
  canManageEntries = false,
  onCreateEntry,
  onEditEntry,
  onDeleteEntry,
}: {
  entries: McpCatalogEntryOut[] | undefined;
  loading: boolean;
  error?: unknown;
  onRetry?: () => void;
  onSelectPreset?: (key: string) => void;
  configuredKeys?: ReadonlySet<string>;
  canManageEntries?: boolean;
  onCreateEntry?: () => void;
  onEditEntry?: (entry: AdminCatalogEntryOut) => void;
  onDeleteEntry?: (entry: AdminCatalogEntryOut) => void;
}) {
  const [search, setSearch] = useState("");
  const canAdd = onSelectPreset != null;

  if (loading) {
    return (
      <Card>
        <CardHeader title="Available MCPs" />
        <CardBody className="py-10 text-center text-sm text-fg-muted">Loading catalog...</CardBody>
      </Card>
    );
  }

  if (error) {
    return (
      <Card>
        <CardHeader title="Available MCPs" />
        <CardBody className="px-5">
          <ApiErrorView error={error} title="Could not load catalog" onRetry={onRetry} />
        </CardBody>
      </Card>
    );
  }

  if (!entries || entries.length === 0) {
    const description = canManageEntries
      ? "No catalog entries yet. Create one to make an MCP available to workspaces."
      : "No MCPs are available to this workspace yet. Ask a superadmin to add one.";
    return (
      <Card>
        <CardHeader title="Available MCPs" />
        <CardBody className="py-6">
          <EmptyState
            title="No MCPs available"
            description={description}
            icon={<SearchX className="h-5 w-5" aria-hidden="true" />}
            action={
              canManageEntries && onCreateEntry ? (
                <Button size="sm" onClick={onCreateEntry}>
                  <Plus className="h-4 w-4" />
                  New catalog entry
                </Button>
              ) : undefined
            }
          />
        </CardBody>
      </Card>
    );
  }

  const query = search.trim().toLowerCase();
  const filtered = query
    ? entries.filter((entry) =>
        [entry.name, entry.key, entry.description].some((value) =>
          value?.toLowerCase().includes(query),
        ),
      )
    : entries;

  return (
    <Card>
      <CardHeader
        title="Available MCPs"
        description="Pick an MCP to add. Image, command, and persistence are defined by the catalog entry."
        actions={
          <Input
            type="search"
            aria-label="Search catalog"
            placeholder="Search name, key, or description"
            className="w-full sm:w-64"
            value={search}
            onChange={(event) => setSearch(event.target.value)}
          />
        }
      />
      <CardBody className="p-0">
        {filtered.length === 0 ? (
          <div className="px-5 py-6">
            <EmptyState
              title="No matching MCPs"
              description={`No catalog entries match "${search.trim()}".`}
              icon={<SearchX className="h-5 w-5" aria-hidden="true" />}
              action={
                <Button variant="secondary" size="sm" onClick={() => setSearch("")}>
                  Clear search
                </Button>
              }
            />
          </div>
        ) : (
          <div className="divide-y divide-border-default">
            {filtered.map((entry) => {
              const metadata = catalogMetadata(entry);
              const configured = configuredKeys?.has(entry.key) ?? false;
              const hasActions = canAdd || (canManageEntries && (onEditEntry || onDeleteEntry));
              return (
                <div
                  key={entry.key}
                  className="grid gap-4 px-5 py-4 lg:grid-cols-[minmax(0,1fr)_auto] lg:items-center"
                >
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-2.5">
                      <Icon
                        name={getMcpIcon(entry.key)}
                        category="mcp"
                        size={24}
                        className="shrink-0"
                      />
                      <h3 className="font-medium text-fg">{entry.name}</h3>
                      <code className="rounded bg-bg-muted px-1.5 py-0.5 font-mono text-caption text-fg-muted">
                        {entry.key}
                      </code>
                      {configured ? (
                        <Badge
                          variant="success"
                          title="An MCP from this entry exists in this workspace"
                        >
                          <Check className="h-3 w-3" aria-hidden="true" />
                          Configured in workspace
                        </Badge>
                      ) : null}
                    </div>
                    <p className="mt-1 text-xs text-fg-muted">{entry.description}</p>
                    <CatalogEntryBadges entry={entry} className="mt-2" />
                    <HighPrivilegeWarning entry={entry} className="mt-1.5" />
                    <code className="mt-2 block max-w-full truncate rounded bg-bg-muted px-2 py-1.5 font-mono text-xs text-fg-muted">
                      {entry.image}
                    </code>
                    {entry.command?.length ? (
                      <code className="mt-1.5 block truncate rounded bg-bg-muted px-2 py-1.5 font-mono text-xs text-fg-muted">
                        {entry.command.join(" ")}
                      </code>
                    ) : null}
                    {entry.persistent && entry.data_path ? (
                      <p className="mt-1.5 text-xs text-fg-faint">
                        Data persisted at <code className="font-mono">{entry.data_path}</code>
                      </p>
                    ) : null}
                    {metadata ? (
                      <p className="mt-1.5 flex flex-wrap items-center gap-x-2 gap-y-1 text-caption text-fg-faint">
                        {metadata.seed_hash ? (
                          <span className="font-mono" title={metadata.seed_hash}>
                            seed {metadata.seed_hash.slice(0, 8)}
                          </span>
                        ) : null}
                        <span>row revision {metadata.revision}</span>
                        {metadata.updated_by ? <span>updated by {metadata.updated_by}</span> : null}
                        {metadata.updated_at ? (
                          <span>{formatDateTime(metadata.updated_at)}</span>
                        ) : null}
                      </p>
                    ) : null}
                  </div>

                  {hasActions ? (
                    <div className="flex flex-wrap items-center gap-2 lg:justify-end">
                      {canAdd ? (
                        <Button size="sm" onClick={() => onSelectPreset?.(entry.key)}>
                          <Plus className="h-3.5 w-3.5" />
                          Add MCP
                        </Button>
                      ) : null}
                      {canManageEntries && onEditEntry && metadata ? (
                        <Button size="sm" variant="secondary" onClick={() => onEditEntry(metadata)}>
                          <Pencil className="h-3.5 w-3.5" />
                          Edit
                        </Button>
                      ) : null}
                      {canManageEntries && onDeleteEntry && metadata ? (
                        <Button size="sm" variant="ghost" onClick={() => onDeleteEntry(metadata)}>
                          <Trash2 className="h-3.5 w-3.5" />
                          Delete
                        </Button>
                      ) : null}
                    </div>
                  ) : null}
                </div>
              );
            })}
          </div>
        )}
      </CardBody>
    </Card>
  );
}
