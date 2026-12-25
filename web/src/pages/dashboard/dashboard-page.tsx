import { Link } from "@tanstack/react-router";
import { PageLayout } from "@ui/layout/PageLayout";
import { Card, CardBody, CardHeader } from "@ui/ui/Card";
import { EmptyState } from "@ui/ui/EmptyState";
import { ApiErrorView } from "@ui/ui/ErrorState";
import { Loading } from "@ui/ui/LoadingSpinner";
import { StatCard } from "@ui/ui/StatCard";
import { StatusBadge } from "@ui/ui/StatusBadge";
import { useAgents, useAudit, useCacheStats, useMcps, usePolicies } from "../../api/hooks";
import type { AuditEntry, McpOut } from "../../api/types";
import { Icon } from "../../components/ui/icon";
import { useWorkspace } from "../../contexts/workspace-context";
import { formatEpochSec } from "../../lib/format";
import { SystemStatusCard } from "./system-status-card";

export function DashboardPage() {
  const { workspace } = useWorkspace();
  const mcps = useMcps(workspace?.id ?? 0);
  const agents = useAgents(workspace?.id ?? 0);
  const policies = usePolicies(workspace?.id ?? 0);
  const cache = useCacheStats(workspace?.id);
  const audit = useAudit({ limit: 8, offset: 0, workspace_id: workspace?.id }, workspace != null);

  const mcpRows: McpOut[] = mcps.data ?? [];
  const connected = mcpRows.filter((p: McpOut) => p.status === "connected").length;
  const tools = mcpRows.reduce((acc: number, p: McpOut) => acc + (p.tool_count ?? 0), 0);

  return (
    <PageLayout
      title="Dashboard"
      subtitle={
        workspace ? (
          <>
            <Link to="/workspaces" className="hover:text-accent-700 hover:underline">
              {workspace.name}
            </Link>{" "}
            overview
          </>
        ) : (
          "Gateway overview"
        )
      }
    >
      <div className="flex flex-col gap-6">
        <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
          <StatCard
            label="MCPs"
            value={`${connected}/${mcpRows.length}`}
            icon={<Icon name="server" category="ui" size={16} />}
            to="/mcps"
            loading={mcps.isLoading}
            error={mcps.isError ? "Could not load MCPs" : undefined}
            onRetry={() => mcps.refetch()}
            hint={`${tools} tools exposed`}
          />
          <StatCard
            label="Agents"
            value={agents.data?.length ?? 0}
            icon={<Icon name="agent" category="ui" size={16} />}
            to="/agents"
            loading={agents.isLoading}
            error={agents.isError ? "Could not load agents" : undefined}
            onRetry={() => agents.refetch()}
          />
          <StatCard
            label="Policies"
            value={policies.data?.length ?? 0}
            icon={<Icon name="policy" category="ui" size={16} />}
            to="/policies"
            loading={policies.isLoading}
            error={policies.isError ? "Could not load policies" : undefined}
            onRetry={() => policies.refetch()}
          />
          <StatCard
            label="Cache"
            value={cache.data?.entries ?? 0}
            icon={<Icon name="cache" category="ui" size={16} />}
            to="/cache"
            loading={cache.isLoading}
            error={cache.isError ? "Could not load cache stats" : undefined}
            onRetry={() => cache.refetch()}
            hint={`${cache.data?.hits ?? 0} hits · ${cache.data?.misses ?? 0} misses`}
          />
        </div>

        <SystemStatusCard spoolPending={audit.data?.spool_pending} />

        <div className="grid grid-cols-1 items-start gap-6 lg:grid-cols-2">
          <Card>
            <CardHeader
              title="MCPs"
              actions={
                <Link to="/mcps" className="text-sm font-medium text-accent-600 hover:underline">
                  View all
                </Link>
              }
            />
            <CardBody className="p-0">
              {mcps.isLoading ? (
                <Loading label="Loading MCPs…" />
              ) : mcps.isError ? (
                <div className="px-5 py-4">
                  <ApiErrorView
                    error={mcps.error}
                    title="Could not load MCPs"
                    onRetry={() => mcps.refetch()}
                  />
                </div>
              ) : mcpRows.length === 0 ? (
                <EmptyState
                  title="No MCPs configured"
                  description="Add an MCP from the catalog to see it here."
                />
              ) : (
                <ul className="divide-y divide-border-default">
                  {mcpRows.slice(0, 5).map((p) => (
                    <li key={p.id} className="flex items-center justify-between gap-3 px-5 py-3">
                      <div className="min-w-0">
                        <Link
                          to="/mcps/configured"
                          search={{ q: p.name }}
                          className="block truncate text-sm font-medium text-fg hover:text-accent-700 hover:underline"
                        >
                          {p.name}
                        </Link>
                        <p className="text-xs text-fg-muted">
                          {p.tool_count ?? 0} tools · last seen {formatEpochSec(p.last_seen)}
                        </p>
                      </div>
                      <StatusBadge status={p.status} />
                    </li>
                  ))}
                </ul>
              )}
            </CardBody>
          </Card>

          <Card>
            <CardHeader
              title="Recent activity"
              actions={
                <Link to="/audit" className="text-sm font-medium text-accent-600 hover:underline">
                  View all
                </Link>
              }
            />
            <CardBody className="p-0">
              {audit.isLoading ? (
                <Loading label="Loading activity…" />
              ) : audit.isError ? (
                <div className="px-5 py-4">
                  <ApiErrorView
                    error={audit.error}
                    title="Could not load recent activity"
                    onRetry={() => audit.refetch()}
                  />
                </div>
              ) : (audit.data?.items ?? []).length === 0 ? (
                <EmptyState
                  title="No activity yet"
                  description="Tool calls and admin actions will appear here."
                />
              ) : (
                <ul className="divide-y divide-border-default">
                  {(audit.data?.items ?? []).map((entry: AuditEntry) => {
                    const details = entry.details ?? {};
                    const tool = entry.tool;
                    const cached = details.cached === true;
                    return (
                      <li
                        key={entry.id}
                        className="flex items-center justify-between gap-3 px-5 py-3"
                      >
                        <div className="min-w-0">
                          <p className="truncate text-sm font-medium text-fg">{entry.summary}</p>
                          <p className="text-xs text-fg-muted">
                            {entry.operation}
                            {tool ? <span className="font-normal"> · {tool}</span> : null}
                            {cached ? " · cached" : ""}
                          </p>
                        </div>
                        {entry.status ? <StatusBadge status={entry.status} /> : null}
                      </li>
                    );
                  })}
                </ul>
              )}
            </CardBody>
          </Card>
        </div>
      </div>
    </PageLayout>
  );
}
