import { Link } from "@tanstack/react-router";
import { Icon } from "../../components/ui/icon";
import {
  useAgents,
  useAudit,
  useCacheStats,
  useMcps,
  usePolicies,
} from "../../api/hooks";
import type { AuditEntry, McpOut } from "../../api/types";
import { Card, CardBody, CardHeader } from "../../components/ui/card";
import { StatusBadge } from "../../components/ui/status-badge";
import { StatCard } from "../../components/ui/stat-card";
import { formatEpochSec } from "../../lib/utils";
import { useWorkspace } from "../../contexts/workspace-context";
import { PageHeader } from "../../components/ui/page-header";

export function DashboardPage() {
  const { workspace } = useWorkspace();
  const mcps = useMcps(workspace?.id ?? 0);
  const agents = useAgents(workspace?.id ?? 0);
  const policies = usePolicies(workspace?.id ?? 0);
  const cache = useCacheStats(workspace?.id);
  const audit = useAudit(
    { limit: 8, offset: 0, workspace_id: workspace?.id },
    workspace != null,
  );

  const mcpRows: McpOut[] = mcps.data ?? [];
  const connected = mcpRows.filter((p: McpOut) => p.status === "connected").length;
  const tools = mcpRows.reduce((acc: number, p: McpOut) => acc + (p.tool_count ?? 0), 0);

  return (
    <div className="mx-auto flex max-w-6xl flex-col gap-6">
      <PageHeader
        title="Dashboard"
        description={workspace ? `${workspace.name} overview` : "Gateway overview"}
      />

      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <StatCard
          label="MCPs"
          value={`${connected}/${mcpRows.length}`}
          icon={<Icon name="server" category="ui" size={16} />}
          to="/mcps"
          loading={mcps.isLoading}
          error={mcps.isError ? "Could not load MCPs" : undefined}
          hint={`${tools} tools exposed`}
        />
        <StatCard
          label="Agents"
          value={agents.data?.length ?? 0}
          icon={<Icon name="agent" category="ui" size={16} />}
          to="/agents"
          loading={agents.isLoading}
          error={agents.isError ? "Could not load agents" : undefined}
        />
        <StatCard
          label="Policies"
          value={policies.data?.length ?? 0}
          icon={<Icon name="policy" category="ui" size={16} />}
          to="/policies"
          loading={policies.isLoading}
          error={policies.isError ? "Could not load policies" : undefined}
        />
        <StatCard
          label="Cache"
          value={cache.data?.entries ?? 0}
          icon={<Icon name="cache" category="ui" size={16} />}
          to="/cache"
          loading={cache.isLoading}
          error={cache.isError ? "Could not load cache stats" : undefined}
          hint={`${cache.data?.hits ?? 0} hits · ${cache.data?.misses ?? 0} misses`}
        />
      </div>

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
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
              <p className="px-5 py-8 text-center text-sm text-fg-muted">Loading MCPs…</p>
            ) : mcps.isError ? (
              <p className="px-5 py-8 text-center text-sm text-danger-500">
                Could not load MCPs. Try refreshing.
              </p>
            ) : mcpRows.length === 0 ? (
              <p className="px-5 py-8 text-center text-sm text-fg-muted">No MCPs configured.</p>
            ) : (
              <ul className="divide-y divide-border-default">
                {mcpRows.slice(0, 5).map((p) => (
                  <li key={p.id} className="flex items-center justify-between gap-3 px-5 py-3">
                    <div className="min-w-0">
                      <p className="truncate text-sm font-medium text-fg">{p.name}</p>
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
              <p className="px-5 py-8 text-center text-sm text-fg-muted">Loading activity…</p>
            ) : audit.isError ? (
              <p className="px-5 py-8 text-center text-sm text-danger-500">
                Could not load recent activity. Try refreshing.
              </p>
            ) : (audit.data?.items ?? []).length === 0 ? (
              <p className="px-5 py-8 text-center text-sm text-fg-muted">No activity yet.</p>
            ) : (
              <ul className="divide-y divide-border-default">
                {(audit.data?.items ?? []).map((entry: AuditEntry) => {
                  const details = entry.details ?? {};
                  const tool = entry.tool;
                  const cached = details.cached === true;
                  return (
                    <li key={entry.id} className="flex items-center justify-between gap-3 px-5 py-3">
                      <div className="min-w-0">
                        <p className="truncate text-sm font-medium text-fg">
                          {entry.summary}
                        </p>
                        <p className="text-xs text-fg-muted">
                          {entry.operation}
                          {tool ? (
                            <span className="font-normal"> · {tool}</span>
                          ) : null}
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
  );
}
