import { Link } from "@tanstack/react-router";
import { Badge } from "@ui/ui/Badge";
import { Dialog } from "@ui/ui/Dialog";
import { EmptyState } from "@ui/ui/EmptyState";
import { ApiErrorView } from "@ui/ui/ErrorState";
import { Loading } from "@ui/ui/LoadingSpinner";
import { Wrench } from "lucide-react";
import { useAgentTools } from "../../api/hooks";
import type { AgentOut } from "../../api/types";

/**
 * Superadmin effective-tool preview: GET /api/admin/agents/{id}/tools returns
 * only tools the agent's current grant allows, already namespaced
 * ({ws}__{mcp}__{tool}) and grouped per connected MCP handle. The backend
 * route is admin-only, so the row action that opens this is admin-only too.
 */
export function AgentToolsPreviewDialog({
  agent,
  onClose,
}: {
  agent: AgentOut | null;
  onClose: () => void;
}) {
  const tools = useAgentTools(agent?.id ?? null);
  const groups = [...(tools.data ?? [])].sort((a, b) => a.mcp_name.localeCompare(b.mcp_name));

  return (
    <Dialog
      open={agent != null}
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
      title={agent ? `Effective tools for ${agent.name}` : "Effective tools"}
      description="Tools this agent can call right now, grouped by MCP. Only connected MCPs in the agent's workspace are listed, and tool names are the namespaced names agents see."
      maxWidth="max-w-2xl"
    >
      {tools.isLoading ? (
        <Loading label="Loading effective tools…" />
      ) : tools.isError ? (
        <ApiErrorView
          error={tools.error}
          title="Could not load effective tools"
          onRetry={() => tools.refetch()}
        />
      ) : groups.length === 0 ? (
        <EmptyState
          icon={<Wrench className="h-8 w-8" />}
          title="No effective tools"
          description="No connected MCP in this workspace grants tools to this agent's policies. Assign a policy or widen its tool grants."
        />
      ) : (
        <ul
          aria-label="Effective tools by MCP"
          className="flex max-h-120 flex-col gap-3 overflow-y-auto"
        >
          {groups.map((group) => (
            <li
              key={group.mcp_id}
              className="rounded-md border border-border-default bg-bg-muted p-3"
            >
              <div className="mb-2 flex items-center justify-between gap-2">
                <Link
                  to="/mcps/configured"
                  search={{ q: group.mcp_name }}
                  className="font-medium text-fg hover:text-accent-700 hover:underline"
                  title={`Open ${group.mcp_name} in Configured MCPs`}
                >
                  {group.mcp_name}
                </Link>
                <Badge variant="neutral">
                  {group.tools.length} {group.tools.length === 1 ? "tool" : "tools"}
                </Badge>
              </div>
              {group.tools.length === 0 ? (
                <p className="text-xs text-fg-muted">No allowed tools on this MCP.</p>
              ) : (
                <ul className="flex flex-col gap-1">
                  {group.tools.map((tool) => (
                    <li
                      key={tool}
                      className="break-all rounded-sm bg-bg-inset px-2 py-1 font-mono text-xs text-fg"
                    >
                      {tool}
                    </li>
                  ))}
                </ul>
              )}
            </li>
          ))}
        </ul>
      )}
    </Dialog>
  );
}
