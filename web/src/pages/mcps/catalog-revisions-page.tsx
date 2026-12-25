import { useNavigate, useSearch } from "@tanstack/react-router";
import { PageLayout } from "@ui/layout/PageLayout";
import { Badge } from "@ui/ui/Badge";
import { Button } from "@ui/ui/Button";
import { Card, CardBody, CardHeader } from "@ui/ui/Card";
import { ConfirmDialog } from "@ui/ui/ConfirmDialog";
import { type Column, DataTable } from "@ui/ui/DataTable";
import { EmptyState } from "@ui/ui/EmptyState";
import { ApiErrorView } from "@ui/ui/ErrorState";
import { Loading } from "@ui/ui/LoadingSpinner";
import { RevisionBadge } from "@ui/ui/StatusBadge";
import { Download, History, Rocket, Undo2 } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { errorDetail } from "../../api/errors";
import {
  useAdminCatalog,
  useCatalogRevision,
  useCatalogRevisions,
  usePromoteCatalogRevision,
  useRollbackCatalogRevision,
} from "../../api/hooks";
import type {
  CatalogPromoteOut,
  CatalogRevisionDetailOut,
  CatalogRevisionOut,
  HitlRecheckMcp,
  HitlRecheckReport,
} from "../../api/types";
import { formatDateTime, truncateMiddle } from "../../lib/format";
import { snapshotExportPayload, snapshotFilename } from "./catalog-snapshot";

/** Narrowed shapes for the JSON-dict fields (diff / HITL impact). */
interface CatalogDiffChange {
  key: string;
  fields?: Record<string, { from: unknown; to: unknown }>;
  env_changes?: { added?: string[]; removed?: string[]; changed?: string[] };
}

interface CatalogDiff {
  added?: string[];
  removed?: string[];
  changed?: CatalogDiffChange[];
}

interface HitlImpactGrant {
  policy_id: number | null;
  tool_name: string | null;
  tool_class: string | null;
}

interface HitlImpactEntry {
  catalog_key: string;
  mcp_name: string;
  change: string;
  grants: HitlImpactGrant[];
}

function asDiff(value: unknown): CatalogDiff {
  return (value ?? {}) as CatalogDiff;
}

function stateBadge(state: string) {
  if (state === "promoted") return <Badge variant="success">Promoted</Badge>;
  if (state === "staged") return <Badge variant="info">Staged</Badge>;
  if (state === "rejected") return <Badge variant="danger">Rejected</Badge>;
  return <Badge variant="neutral">{state}</Badge>;
}

function recheckBadge(revision: CatalogRevisionOut) {
  const status = revision.hitl_recheck_status ?? "pending";
  if (status === "complete") return <Badge variant="success">Re-checked</Badge>;
  if (status === "unavailable") return <Badge variant="warning">Re-check unavailable</Badge>;
  return <Badge variant="neutral">Re-check pending</Badge>;
}

function recheckToastDescription(result: CatalogPromoteOut): string {
  const report = result.hitl_recheck_report as unknown as HitlRecheckReport | undefined;
  const flagged = report?.summary?.flagged_mcp_count ?? 0;
  if (result.hitl_recheck_status === "complete") {
    return flagged > 0
      ? `HITL re-check complete: ${flagged} MCP(s) flagged for review.`
      : "HITL re-check complete: no findings.";
  }
  if (result.hitl_recheck_status === "unavailable") {
    return "HITL re-check unavailable for at least one MCP; review the revision detail.";
  }
  return "HITL re-check still running; review the revision detail shortly.";
}

function DiffSummary({ diff, emptyText }: { diff: CatalogDiff; emptyText: string }) {
  const added = diff.added ?? [];
  const removed = diff.removed ?? [];
  const changed = diff.changed ?? [];
  if (added.length === 0 && removed.length === 0 && changed.length === 0) {
    return <p className="text-sm text-fg-muted">{emptyText}</p>;
  }
  return (
    <div className="flex flex-col gap-3 text-sm">
      {added.length > 0 ? (
        <p>
          <span className="font-medium text-fg">Added keys:</span>{" "}
          <span className="text-fg-muted">{added.join(", ")}</span>
        </p>
      ) : null}
      {removed.length > 0 ? (
        <p>
          <span className="font-medium text-fg">Removed keys:</span>{" "}
          <span className="text-fg-muted">{removed.join(", ")}</span>
        </p>
      ) : null}
      {changed.map((entry) => (
        <div key={entry.key}>
          <span className="font-medium text-fg">{entry.key}</span>
          <ul className="ml-4 list-disc text-fg-muted">
            {Object.entries(entry.fields ?? {}).map(([field, change]) => (
              <li key={field}>
                {field}: <code>{String(change.from ?? "—")}</code> →{" "}
                <code>{String(change.to ?? "—")}</code>
              </li>
            ))}
            {(entry.env_changes?.added ?? []).length > 0 ? (
              <li>env added: {(entry.env_changes?.added ?? []).join(", ")}</li>
            ) : null}
            {(entry.env_changes?.removed ?? []).length > 0 ? (
              <li>env removed: {(entry.env_changes?.removed ?? []).join(", ")}</li>
            ) : null}
            {(entry.env_changes?.changed ?? []).length > 0 ? (
              <li>env changed: {(entry.env_changes?.changed ?? []).join(", ")}</li>
            ) : null}
          </ul>
        </div>
      ))}
    </div>
  );
}

function RecheckMcpFindings({ mcp }: { mcp: HitlRecheckMcp }) {
  const dead = mcp.dead_hitl_grants ?? [];
  const fresh = mcp.new_tools_under_grants ?? [];
  const coverage = (mcp.class_coverage ?? []).filter(
    (item) => item.delta !== 0 || item.added_tools.length > 0 || item.removed_tools.length > 0,
  );
  const classChanged = mcp.class_changed_tools ?? [];
  return (
    <div className="rounded-md border border-border p-3">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-sm font-medium text-fg">{mcp.mcp_name}</span>
        <code className="text-xs text-fg-muted">{mcp.catalog_key}</code>
        {mcp.status === "complete" ? (
          <Badge variant="success">Compared</Badge>
        ) : (
          <Badge variant="warning">Unavailable</Badge>
        )}
        {mcp.flagged ? <Badge variant="danger">Flagged</Badge> : null}
      </div>
      {mcp.status !== "complete" ? (
        <p className="mt-2 text-sm text-fg-muted">
          {mcp.reason ?? "Tool lists could not be compared for this MCP."}
        </p>
      ) : (
        <div className="mt-2 flex flex-col gap-1.5 text-sm text-fg-muted">
          {dead.length > 0 ? (
            <p>
              <span className="font-medium text-danger-600">Dead HITL grants:</span>{" "}
              {dead.map((g) => `${g.tool_name} (policy ${g.policy_id ?? "?"})`).join(", ")} — the
              tool no longer exists; update or remove the grant.
            </p>
          ) : null}
          {fresh.length > 0 ? (
            <p>
              <span className="font-medium text-fg">New tools under existing grants:</span>{" "}
              {fresh
                .map(
                  (m) =>
                    `${m.tool_name} (${m.tool_class}, ${m.grant_kind}, policy ${m.policy_id ?? "?"}${m.requires_hitl ? ", HITL" : ""})`,
                )
                .join(", ")}
            </p>
          ) : null}
          {coverage.map((item) => (
            <p key={`${item.tool_class}-${item.policy_id}`}>
              <span className="font-medium text-fg">
                {item.tool_class} coverage (policy {item.policy_id ?? "?"}),
              </span>{" "}
              {item.pre_count} → {item.post_count} tools ({item.delta >= 0 ? "+" : ""}
              {item.delta}){item.requires_hitl ? " — HITL class grant" : ""}
            </p>
          ))}
          {classChanged.length > 0 ? (
            <p>
              <span className="font-medium text-fg">Class changed:</span>{" "}
              {classChanged
                .map((c) => `${c.tool_name}: ${c.from_class} → ${c.to_class}`)
                .join(", ")}
            </p>
          ) : null}
          {(mcp.removed_tools ?? []).length > 0 ? (
            <p>Removed tools: {(mcp.removed_tools ?? []).join(", ")}</p>
          ) : null}
          {(mcp.added_tools ?? []).length > 0 ? (
            <p>Added tools: {(mcp.added_tools ?? []).join(", ")}</p>
          ) : null}
          {!mcp.flagged ? <p>No findings for this MCP.</p> : null}
        </div>
      )}
    </div>
  );
}

function RecheckReportView({ detail }: { detail: CatalogRevisionDetailOut }) {
  const report = (detail.hitl_recheck_report ?? {}) as unknown as HitlRecheckReport;
  const mcps = report.mcps ?? [];
  if (report.reason) {
    return <p className="text-sm text-fg-muted">{report.reason}</p>;
  }
  if (detail.hitl_recheck_status === "pending" || report.status === "pending") {
    return (
      <p className="text-sm text-fg-muted">
        The HITL re-check runs after promotion, once affected MCPs have relaunched with the new
        catalog. {mcps.length > 0 ? "A pre-promotion capture is already recorded." : ""}
      </p>
    );
  }
  if (mcps.length === 0) {
    return (
      <p className="text-sm text-fg-muted">
        No MCPs were affected by this promotion, so there was nothing to re-check.
      </p>
    );
  }
  return (
    <div className="flex flex-col gap-3">
      <p className="text-sm text-fg-muted">
        Compared pre- and post-promotion tool lists for {mcps.length}{" "}
        {mcps.length === 1 ? "MCP" : "MCPs"}
        {report.completed_at ? ` (completed ${formatDateTime(report.completed_at)})` : ""}. Findings
        are guidance only — promotion already applied; update grants, re-promote, or roll back as
        needed.
      </p>
      {mcps.map((mcp) => (
        <RecheckMcpFindings key={mcp.mcp_id} mcp={mcp} />
      ))}
    </div>
  );
}

export function CatalogRevisionsPage() {
  const revisions = useCatalogRevisions();
  const adminCatalog = useAdminCatalog();
  const promote = usePromoteCatalogRevision();
  const rollback = useRollbackCatalogRevision();

  const [promoteOpen, setPromoteOpen] = useState(false);
  const [rollbackOpen, setRollbackOpen] = useState(false);

  const rows = revisions.data?.revisions ?? [];
  const promotedId = revisions.data?.promoted_revision_id ?? null;
  const previousId = revisions.data?.previous_promoted_revision_id ?? null;
  const expectedRevision = adminCatalog.data?.revision;

  // Selection is URL state (?revision=<id>), derived on every render. A
  // valid param wins; an absent/unknown id derives the old auto-default
  // (currently promoted revision, else the latest) with no mount writes.
  const navigate = useNavigate();
  const search = useSearch({ from: "/protected/admin/mcps/revisions" });
  const selectedId =
    (search.revision != null && rows.some((row) => row.id === search.revision)
      ? search.revision
      : null) ??
    promotedId ??
    rows[rows.length - 1]?.id ??
    null;
  const selectRevision = (id: number) => {
    void navigate({
      to: "/mcps/revisions",
      search: (prev) => ({ ...prev, revision: id }),
    });
  };

  const detail = useCatalogRevision(selectedId);
  const detailData = detail.data;
  const isPromoted = selectedId !== null && selectedId === promotedId;
  const promoteDisabledReason = isPromoted
    ? "Already the promoted revision"
    : expectedRevision === undefined
      ? "Catalog revision still loading"
      : undefined;
  const rollbackDisabledReason =
    previousId === null
      ? "No previous promoted revision to roll back to"
      : expectedRevision === undefined
        ? "Catalog revision still loading"
        : undefined;

  const onConflictRefresh = () => {
    void revisions.refetch();
    void adminCatalog.refetch();
    void detail.refetch();
  };

  const onPromote = async () => {
    if (selectedId === null || expectedRevision === undefined) return;
    try {
      const result = await promote.mutateAsync({
        id: selectedId,
        expectedRevision,
        expectedPromotedRevisionId: promotedId,
      });
      toast.success(`Revision ${result.revision_id} promoted`, {
        description: recheckToastDescription(result),
      });
      setPromoteOpen(false);
    } catch (err) {
      toast.error("Promote failed", { description: errorDetail(err) });
      onConflictRefresh();
    }
  };

  const onRollback = async () => {
    if (expectedRevision === undefined) return;
    try {
      const result = await rollback.mutateAsync({
        expectedRevision,
        expectedPromotedRevisionId: promotedId,
      });
      toast.success(`Rolled back to revision ${result.revision_id}`, {
        description: recheckToastDescription(result),
      });
      setRollbackOpen(false);
    } catch (err) {
      toast.error("Rollback failed", { description: errorDetail(err) });
      onConflictRefresh();
    }
  };

  const onDownloadSnapshot = () => {
    if (!detailData) return;
    // Mask before serialising: the unmasked snapshot is never stringified.
    const blob = new Blob([JSON.stringify(snapshotExportPayload(detailData), null, 2)], {
      type: "application/json",
    });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = snapshotFilename(detailData);
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
    // Revoke after the click's default action has been queued: revoking in the
    // same tick can cancel the download in some browsers.
    setTimeout(() => URL.revokeObjectURL(url), 0);
  };

  const columns: Column<CatalogRevisionOut>[] = [
    {
      id: "revision",
      header: "Revision",
      cell: (row) => (
        <span className="flex items-center gap-2">
          <span className="font-medium text-fg">#{row.id}</span>
          {row.id === promotedId ? <Badge variant="success">Current</Badge> : null}
          {row.id === previousId ? <Badge variant="neutral">Previous</Badge> : null}
        </span>
      ),
    },
    {
      id: "content_hash",
      header: "Hash",
      cell: (row) => (
        <code className="text-xs text-fg-muted" title={row.content_hash}>
          {truncateMiddle(row.content_hash, 8, 4)}
        </code>
      ),
    },
    { id: "source", header: "Source", cell: (row) => row.source },
    { id: "state", header: "State", cell: (row) => stateBadge(row.state) },
    { id: "recheck", header: "HITL re-check", cell: (row) => recheckBadge(row) },
    {
      id: "created_at",
      header: "Created",
      cell: (row) => formatDateTime(row.created_at),
    },
    {
      id: "promoted_at",
      header: "Promoted",
      cell: (row) => formatDateTime(row.promoted_at),
    },
  ];

  return (
    <PageLayout
      title="Catalog Revisions"
      subtitle="Staged MCP catalog snapshots: review the diff and HITL impact, promote, then review the post-promotion re-check."
      actions={
        <div className="flex items-center gap-2">
          {expectedRevision !== undefined ? <RevisionBadge revision={expectedRevision} /> : null}
          <Button
            variant="secondary"
            disabled={rollbackDisabledReason !== undefined}
            title={rollbackDisabledReason ?? "Re-apply the previous promoted revision"}
            onClick={() => setRollbackOpen(true)}
          >
            <Undo2 className="mr-1.5 h-4 w-4" aria-hidden="true" />
            Roll back
          </Button>
        </div>
      }
    >
      <div className="flex flex-col gap-6">
        <Card>
          <CardHeader
            title="Revisions"
            description="Promoting applies the snapshot to the live catalog and relaunches affected MCPs; the HITL re-check then compares their new tool lists against the pre-promotion capture."
          />
          <CardBody>
            {revisions.isLoading ? (
              <Loading />
            ) : revisions.isError ? (
              <ApiErrorView
                error={revisions.error}
                title="Could not load catalog revisions"
                onRetry={() => revisions.refetch()}
              />
            ) : rows.length === 0 ? (
              <EmptyState
                icon={<History className="h-6 w-6" aria-hidden="true" />}
                title="No catalog revisions yet"
                description="Revisions are captured at startup when the resolved catalog changes."
              />
            ) : (
              <DataTable
                data={[...rows].reverse()}
                columns={columns}
                keyExtractor={(row) => row.id}
                caption="Staged catalog revisions"
                onRowClick={(row) => selectRevision(row.id)}
              />
            )}
          </CardBody>
        </Card>

        {selectedId === null ? (
          <EmptyState
            icon={<History className="h-6 w-6" aria-hidden="true" />}
            title="Select a revision"
            description="Pick a revision above to review its diff, HITL impact, and re-check report."
          />
        ) : detail.isLoading ? (
          <Loading />
        ) : detail.isError ? (
          <ApiErrorView
            error={detail.error}
            title="Could not load revision detail"
            onRetry={() => detail.refetch()}
          />
        ) : detailData ? (
          <>
            <Card>
              <CardHeader
                title={`Revision #${detailData.id}`}
                description={
                  <span className="flex flex-wrap items-center gap-2">
                    <code className="text-xs" title={detailData.content_hash}>
                      {truncateMiddle(detailData.content_hash, 12, 6)}
                    </code>
                    {stateBadge(detailData.state)}
                    {recheckBadge(detailData)}
                    {detailData.id === promotedId ? (
                      <Badge variant="success">Current promoted</Badge>
                    ) : null}
                    <span className="text-xs text-fg-muted">
                      Source {detailData.source} · Created {formatDateTime(detailData.created_at)}
                      {detailData.promoted_at
                        ? ` · Promoted ${formatDateTime(detailData.promoted_at)}`
                        : ""}
                    </span>
                  </span>
                }
              />
              <CardBody className="flex flex-col gap-2">
                <div className="flex flex-wrap items-center gap-2">
                  <Button
                    disabled={promoteDisabledReason !== undefined}
                    title={promoteDisabledReason ?? `Promote revision ${detailData.id}`}
                    loading={promote.isPending}
                    onClick={() => setPromoteOpen(true)}
                  >
                    <Rocket className="mr-1.5 h-4 w-4" aria-hidden="true" />
                    Promote revision
                  </Button>
                  <Button
                    variant="secondary"
                    title="Download this revision's snapshot as JSON with header values masked"
                    aria-describedby="catalog-snapshot-masking-caption"
                    onClick={onDownloadSnapshot}
                  >
                    <Download className="mr-1.5 h-4 w-4" aria-hidden="true" />
                    Download snapshot
                  </Button>
                  <span id="catalog-snapshot-masking-caption" className="text-xs text-fg-muted">
                    JSON with header values masked.
                  </span>
                  {promoteDisabledReason ? (
                    <span className="text-xs text-fg-muted">{promoteDisabledReason}</span>
                  ) : null}
                </div>
                <p className="text-sm text-fg-muted">
                  Promotion re-runs preflight, applies the snapshot, and captures pre-promotion tool
                  lists for the HITL re-check. The re-check never blocks promotion — review and act
                  on its findings afterwards.
                </p>
              </CardBody>
            </Card>

            <Card>
              <CardHeader
                title="Diff vs current promoted"
                description="Recomputed on open against the currently promoted revision."
              />
              <CardBody>
                <DiffSummary
                  diff={asDiff(detailData.diff)}
                  emptyText="No differences from the currently promoted revision."
                />
              </CardBody>
            </Card>

            <Card>
              <CardHeader
                title="Stage-time preflight"
                description="The record captured when this revision was staged (and refreshed at promote)."
              />
              <CardBody className="flex flex-col gap-4">
                {detailData.preflight.ok ? (
                  <p className="text-sm text-fg-muted">Preflight passed with no errors.</p>
                ) : (
                  <div className="text-sm text-danger-600">
                    {(detailData.preflight.errors ?? []).map((error) => (
                      <p key={error}>{error}</p>
                    ))}
                  </div>
                )}
                <div>
                  <p className="mb-1 text-sm font-medium text-fg">HITL impact at stage time</p>
                  {(detailData.preflight.hitl_impact as unknown as HitlImpactEntry[] | undefined)
                    ?.length ? (
                    <ul className="flex flex-col gap-1 text-sm text-fg-muted">
                      {(detailData.preflight.hitl_impact as unknown as HitlImpactEntry[]).map(
                        (entry) => (
                          <li key={`${entry.catalog_key}-${entry.mcp_name}`}>
                            <span className="font-medium text-fg">{entry.mcp_name}</span>{" "}
                            <code className="text-xs">{entry.catalog_key}</code> ({entry.change}):
                            grants{" "}
                            {entry.grants
                              .map(
                                (g) =>
                                  `${g.tool_name ?? `class:${g.tool_class ?? "*"}`} (policy ${g.policy_id ?? "?"})`,
                              )
                              .join(", ")}
                          </li>
                        ),
                      )}
                    </ul>
                  ) : (
                    <p className="text-sm text-fg-muted">
                      No requires-HITL grants on MCPs this revision changes.
                    </p>
                  )}
                </div>
              </CardBody>
            </Card>

            <Card>
              <CardHeader
                title="HITL re-check report"
                description="Post-promotion tool-diff findings per affected MCP."
              />
              <CardBody>
                <RecheckReportView detail={detailData} />
              </CardBody>
            </Card>
          </>
        ) : null}
      </div>

      <ConfirmDialog
        open={promoteOpen && selectedId !== null}
        onOpenChange={setPromoteOpen}
        title={`Promote revision ${selectedId ?? ""}?`}
        description="The snapshot is preflighted and applied to the live catalog immediately. Affected MCPs relaunch, then the HITL re-check compares their new tool lists with the pre-promotion capture."
        confirmLabel="Promote revision"
        loading={promote.isPending}
        onConfirm={onPromote}
      />
      <ConfirmDialog
        open={rollbackOpen}
        onOpenChange={setRollbackOpen}
        title="Roll back catalog?"
        description="The previous promoted revision is re-applied and affected MCPs relaunch. A second rollback toggles forward again."
        confirmLabel="Roll back catalog"
        loading={rollback.isPending}
        onConfirm={onRollback}
      />
    </PageLayout>
  );
}
