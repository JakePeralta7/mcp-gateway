import { Badge } from "@ui/ui/Badge";
import { Button } from "@ui/ui/Button";
import { Card, CardBody, CardHeader } from "@ui/ui/Card";
import { ApiErrorView } from "@ui/ui/ErrorState";
import { Database, Plus } from "lucide-react";
import type { McpCatalogEntryOut } from "../../api/types";
import { Icon } from "../../components/ui/icon";
import { getMcpIcon } from "../../lib/mcp-icons";

export function CatalogBrowser({
  entries,
  loading,
  error,
  onRetry,
  onSelectPreset,
}: {
  entries: McpCatalogEntryOut[] | undefined;
  loading: boolean;
  error?: unknown;
  onRetry?: () => void;
  onSelectPreset?: (key: string) => void;
}) {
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
    return (
      <Card>
        <CardHeader title="Available MCPs" />
        <CardBody className="py-10 text-center text-sm text-fg-muted">
          No MCPs available in the catalog
        </CardBody>
      </Card>
    );
  }

  return (
    <Card>
      <CardHeader
        title="Available MCPs"
        description="Pick an MCP to add. Image, command, and persistence are defined by the catalog entry."
      />
      <CardBody className="p-0">
        <div className="divide-y divide-border-default">
          {entries.map((entry) => (
            <div
              key={entry.key}
              className="grid gap-4 px-5 py-4 lg:grid-cols-[minmax(0,1fr)_auto] lg:items-center"
            >
              <div className="min-w-0">
                <div className="flex items-center gap-2.5">
                  <Icon
                    name={getMcpIcon(entry.key)}
                    category="mcp"
                    size={24}
                    className="shrink-0"
                  />
                  <div className="flex items-center gap-2">
                    <h3 className="font-medium text-fg">{entry.name}</h3>
                    {entry.persistent ? (
                      <Badge variant="warning">
                        <Database className="mr-1 h-3 w-3" />
                        persistent
                      </Badge>
                    ) : (
                      <Badge variant="neutral">ephemeral</Badge>
                    )}
                  </div>
                </div>
                <p className="mt-1 text-xs text-fg-muted">{entry.description}</p>
                <code className="mt-2 inline-flex max-w-full items-center gap-1.5 truncate rounded bg-bg-muted px-2 py-1.5 font-mono text-xs text-fg-muted">
                  {entry.image}
                </code>
                {entry.command?.length ? (
                  <code className="mt-1.5 block truncate rounded bg-bg-muted px-2 py-1.5 font-mono text-xs text-fg-muted">
                    {entry.command.join(" ")}
                  </code>
                ) : null}
                {entry.persistent && entry.data_path ? (
                  <p className="mt-1.5 flex items-center gap-1.5 text-xs text-fg-faint">
                    <Icon name="database" category="ui" size={14} className="shrink-0" />
                    Data persisted at <code className="font-mono">{entry.data_path}</code>
                  </p>
                ) : null}
              </div>

              {onSelectPreset ? (
                <Button
                  size="sm"
                  onClick={() => onSelectPreset(entry.key)}
                  className="justify-self-start lg:justify-self-end"
                >
                  <Plus className="h-3.5 w-3.5" />
                  Add MCP
                </Button>
              ) : null}
            </div>
          ))}
        </div>
      </CardBody>
    </Card>
  );
}
