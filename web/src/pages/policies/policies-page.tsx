import { Link, useNavigate, useSearch } from "@tanstack/react-router";
import { PageLayout } from "@ui/layout/PageLayout";
import { Badge } from "@ui/ui/Badge";
import { Button } from "@ui/ui/Button";
import { Card, CardBody, CardHeader } from "@ui/ui/Card";
import { type Column, DataTable } from "@ui/ui/DataTable";
import { EmptyState } from "@ui/ui/EmptyState";
import { ApiErrorView } from "@ui/ui/ErrorState";
import { Loading } from "@ui/ui/LoadingSpinner";
import { StatCard } from "@ui/ui/StatCard";
import { Plus, ShieldCheck } from "lucide-react";
import { useState } from "react";
import { useDeletePolicy, usePolicies, useWorkspaceRole } from "../../api/hooks";
import type { AllowedIPOut, PolicyOut } from "../../api/types";
import { Icon } from "../../components/ui/icon";
import { DeleteDialog } from "../../components/ui/resource";
import { useWorkspace } from "../../contexts/workspace-context";
import { countLabel, truncate } from "../../lib/utils";
import { PolicyFormDialog } from "./policy-form-dialog";

const ipColumns: Column<AllowedIPOut>[] = [
  { id: "label", header: "Label", cell: (ip) => <span className="text-fg">{ip.label}</span> },
  {
    id: "cidr",
    header: "CIDR",
    cell: (ip) => <span className="font-mono text-fg-muted">{ip.cidr}</span>,
  },
  {
    id: "enabled",
    header: "Status",
    cell: (ip) => (
      <Badge variant={ip.enabled ? "success" : "neutral"}>
        {ip.enabled ? "Active" : "Disabled"}
      </Badge>
    ),
  },
];

export function PoliciesPage() {
  const { workspace } = useWorkspace();
  const { isAdmin } = useWorkspaceRole(workspace?.id);
  const policies = usePolicies(workspace?.id ?? 0);
  const deletePolicy = useDeletePolicy(workspace?.id);

  const [createOpen, setCreateOpen] = useState(false);
  // Detail-panel selection is URL state (?policy=<id>), derived from the
  // loaded list on every render; absent/invalid/unknown id = no selection
  // (the old null initial). Syntactically invalid values are overridden to
  // undefined by the validator and dropped by router serialisation;
  // well-formed unknown ids stay in the URL but derive to no selection.
  const navigate = useNavigate();
  const search = useSearch({ from: "/protected/policies" });
  const selectPolicy = (id: number | undefined) => {
    void navigate({
      to: "/policies",
      search: (prev) => ({ ...prev, policy: id }),
    });
  };
  const [editing, setEditing] = useState<PolicyOut | null>(null);
  const [deleting, setDeleting] = useState<PolicyOut | null>(null);

  const policyList = policies.data ?? [];
  const selected =
    search.policy != null ? (policyList.find((p) => p.id === search.policy) ?? null) : null;

  // Calculate security overview stats
  const activePolicies = policyList.length;
  const ipRestrictedCount = policyList.filter(
    (p) => p.allowed_ips && p.allowed_ips.length > 0,
  ).length;
  const hitlToolsCount = policyList.reduce((count, p) => {
    return count + p.permissions.filter((perm) => perm.requires_hitl).length;
  }, 0);
  const statError = policies.isError ? "Could not load" : undefined;

  return (
    <PageLayout
      title="Policies"
      subtitle="Define what agents can do and under what conditions"
      actions={
        isAdmin ? (
          <Button onClick={() => setCreateOpen(true)}>
            <Plus className="h-4 w-4" />
            Create policy
          </Button>
        ) : undefined
      }
    >
      <div className="flex flex-col gap-6">
        {/* Security Overview */}
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
          <StatCard
            label="Active Policies"
            value={activePolicies}
            icon={<Icon name="policy" category="ui" size={16} />}
            error={statError}
            onRetry={() => policies.refetch()}
          />
          <StatCard
            label="IP Restricted"
            value={ipRestrictedCount}
            icon={<Icon name="shield" category="ui" size={16} />}
            error={statError}
            onRetry={() => policies.refetch()}
          />
          <StatCard
            label="HITL Tools"
            value={hitlToolsCount}
            icon={<Icon name="lock" category="ui" size={16} />}
            error={statError}
            onRetry={() => policies.refetch()}
          />
          <StatCard
            label="Agents Assigned"
            value={new Set(policyList.flatMap((p) => p.agents.map((a) => a.id))).size}
            icon={<Icon name="agent" category="ui" size={16} />}
            hint="distinct agents with a policy"
            error={statError}
            onRetry={() => policies.refetch()}
          />
        </div>

        {/* Two-panel layout */}
        <div className="flex flex-col gap-6 lg:flex-row">
          {/* Policy List Panel */}
          <div className="w-full shrink-0 lg:w-80">
            <Card>
              <CardHeader
                description={
                  policies.isError ? "—" : countLabel(policyList.length, "policy", "policies")
                }
              />
              <CardBody className="p-0">
                <div className="max-h-150 overflow-y-auto">
                  {policies.isLoading ? (
                    <Loading label="Loading policies…" />
                  ) : policies.isError ? (
                    <ApiErrorView
                      error={policies.error}
                      title="Could not load policies"
                      onRetry={() => policies.refetch()}
                    />
                  ) : policyList.length === 0 ? (
                    <EmptyState
                      icon={<ShieldCheck className="h-8 w-8" />}
                      title="No policies yet"
                      description="Create policies to define agent permissions."
                      action={
                        isAdmin ? (
                          <Button size="sm" onClick={() => setCreateOpen(true)}>
                            Create policy
                          </Button>
                        ) : undefined
                      }
                    />
                  ) : (
                    <div className="divide-y divide-border-default">
                      {policyList.map((policy) => (
                        <button
                          key={policy.id}
                          type="button"
                          onClick={() => selectPolicy(policy.id)}
                          className={`focus-ring w-full px-4 py-3 text-left transition-colors hover:bg-bg-muted ${
                            selected?.id === policy.id
                              ? "bg-accent-50 border-l-2 border-accent-600"
                              : ""
                          }`}
                        >
                          <div className="flex items-center justify-between">
                            <p className="font-medium text-fg">{policy.name}</p>
                            <div className="flex gap-1">
                              {policy.allowed_ips && policy.allowed_ips.length > 0 && (
                                <Badge variant="warning">IP</Badge>
                              )}
                              {policy.permissions.some((p) => p.requires_hitl) && (
                                <Badge variant="danger">HITL</Badge>
                              )}
                            </div>
                          </div>
                          <p className="mt-1 text-xs text-fg-muted">
                            {policy.description
                              ? truncate(policy.description, 40)
                              : "No description"}
                          </p>
                        </button>
                      ))}
                    </div>
                  )}
                </div>
              </CardBody>
            </Card>
          </div>

          {/* Policy Detail Panel */}
          <div className="flex-1">
            {selected ? (
              <Card>
                <CardHeader
                  title={selected.name}
                  description={selected.description || "No description"}
                  actions={
                    isAdmin ? (
                      <div className="flex gap-2">
                        <Button variant="secondary" size="sm" onClick={() => setEditing(selected)}>
                          Edit
                        </Button>
                        <Button
                          variant="danger-outline"
                          size="sm"
                          onClick={() => setDeleting(selected)}
                        >
                          Delete
                        </Button>
                      </div>
                    ) : undefined
                  }
                />
                <CardBody>
                  <div className="space-y-6">
                    {/* Tool Permissions */}
                    <div>
                      <h3 className="mb-3 text-sm font-medium text-fg">Tool Permissions</h3>
                      {selected.permissions.length === 0 ? (
                        <p className="text-sm text-fg-muted">No permissions configured.</p>
                      ) : (
                        <div className="space-y-3">
                          {Object.entries(
                            selected.permissions.reduce(
                              (acc, perm) => {
                                const mcpName = perm.mcp_name ?? `mcp#${perm.mcp_id}`;
                                if (!acc[mcpName]) acc[mcpName] = [];
                                acc[mcpName].push(perm);
                                return acc;
                              },
                              {} as Record<string, typeof selected.permissions>,
                            ),
                          ).map(([mcpName, perms]) => (
                            <div
                              key={mcpName}
                              className="rounded-md border border-border-default bg-bg-muted p-3"
                            >
                              <p className="mb-2 font-medium text-fg">
                                {perms[0]?.mcp_name ? (
                                  <Link
                                    to="/mcps/configured"
                                    search={{ q: perms[0].mcp_name }}
                                    className="hover:text-accent-600 hover:underline"
                                    title={`Open ${perms[0].mcp_name} in Configured MCPs`}
                                  >
                                    {mcpName}
                                  </Link>
                                ) : (
                                  mcpName
                                )}
                              </p>
                              <div className="space-y-1">
                                {perms.map((perm) => (
                                  <div key={perm.id} className="flex items-center gap-2 text-sm">
                                    <span className="text-fg-muted">
                                      {perm.tool_name
                                        ? truncate(perm.tool_name, 30)
                                        : perm.tool_class
                                          ? `${perm.tool_class} tools`
                                          : "* (all tools)"}
                                    </span>
                                    {perm.tool_class && (
                                      <Badge variant="neutral">{perm.tool_class}</Badge>
                                    )}
                                    {perm.requires_hitl && (
                                      <Badge variant="danger" className="flex items-center gap-1">
                                        <Icon name="lock" category="ui" size={12} />
                                        HITL
                                      </Badge>
                                    )}
                                  </div>
                                ))}
                              </div>
                            </div>
                          ))}
                        </div>
                      )}
                    </div>

                    {/* IP Restrictions */}
                    <div>
                      <h3 className="mb-3 text-sm font-medium text-fg">IP Restrictions</h3>
                      {!selected.allowed_ips || selected.allowed_ips.length === 0 ? (
                        <p className="text-sm text-fg-muted">
                          No IP restrictions (allows all IPs).
                        </p>
                      ) : (
                        <div className="rounded-md border border-border-default">
                          <DataTable
                            data={selected.allowed_ips}
                            columns={ipColumns}
                            keyExtractor={(ip) => ip.cidr}
                            density="compact"
                            containerClassName="max-h-64 overflow-y-auto"
                            caption={`Allowed IP ranges for ${selected.name}`}
                          />
                        </div>
                      )}
                    </div>

                    {/* Assigned Agents */}
                    <div>
                      <h3 className="mb-3 text-sm font-medium text-fg">
                        <Icon name="agent" category="ui" size={16} className="mr-1" />
                        Assigned Agents
                      </h3>
                      {!selected.agents || selected.agents.length === 0 ? (
                        <p className="text-sm text-fg-muted">No agents assigned.</p>
                      ) : (
                        <div className="flex flex-wrap gap-2">
                          {selected.agents.map((a) => (
                            <Link
                              key={a.id}
                              to="/agents"
                              className="flex items-center gap-1.5 rounded-md border border-border-default bg-bg-muted px-2.5 py-1 text-sm hover:border-border-strong hover:bg-bg-inset"
                              title={`Open agents to find ${a.name}`}
                            >
                              {a.name}
                              {!a.enabled && (
                                <span className="text-caption text-fg-muted">(disabled)</span>
                              )}
                            </Link>
                          ))}
                        </div>
                      )}
                    </div>

                    {/* HITL Webhook */}
                    {selected.hitl_webhook_url && (
                      <div>
                        <h3 className="mb-3 text-sm font-medium text-fg">HITL Webhook</h3>
                        <div className="rounded-md border border-border-default bg-bg-muted p-3">
                          <p className="font-mono text-sm text-fg-muted">
                            {selected.hitl_webhook_url}
                          </p>
                        </div>
                      </div>
                    )}
                  </div>
                </CardBody>
              </Card>
            ) : (
              <Card>
                <CardBody>
                  <EmptyState
                    icon={<Icon name="policy" category="ui" size={32} />}
                    title="Select a policy"
                    description="Choose a policy from the list to view its details."
                  />
                </CardBody>
              </Card>
            )}
          </div>
        </div>

        <PolicyFormDialog open={createOpen} onOpenChange={setCreateOpen} onSaved={() => {}} />

        {editing ? (
          <PolicyFormDialog
            open={editing !== null}
            onOpenChange={(open) => !open && setEditing(null)}
            policy={editing}
            onSaved={() => {
              selectPolicy(undefined);
            }}
          />
        ) : null}

        <DeleteDialog
          target={deleting}
          onClose={() => setDeleting(null)}
          mutation={deletePolicy}
          title={(p) => `Delete ${p.name}?`}
          description={(p) => `Policy "${p.name}" will be removed from all agents that use it.`}
          successMessage="Policy deleted"
          onDeleted={() => selectPolicy(undefined)}
        />
      </div>
    </PageLayout>
  );
}
