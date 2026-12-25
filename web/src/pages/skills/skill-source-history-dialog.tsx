import { Badge } from "@ui/ui/Badge";
import { Button } from "@ui/ui/Button";
import { Dialog } from "@ui/ui/Dialog";
import { EmptyState } from "@ui/ui/EmptyState";
import { ApiErrorView } from "@ui/ui/ErrorState";
import { formatFileSize } from "@ui/ui/FileTree";
import { LoadingSpinner } from "@ui/ui/LoadingSpinner";
import { StatusBadge } from "@ui/ui/StatusBadge";
import { useState } from "react";
import type { SkillSourceOut, SkillSourceRevisionOut } from "../../api/skills";
import { formatDateTime, truncateMiddle } from "../../lib/format";
import {
  diffCount,
  manifestBytes,
  manifestFileCount,
  parseDiff,
  parseManifest,
} from "./skill-source-summary";

const REVISION_TONES = {
  staged: "warning",
  applied: "success",
  failed: "danger",
  superseded: "neutral",
} as const;

type RevisionAction = "apply" | "rollback";

function SourceSummary({ source }: { source: SkillSourceOut | null | undefined }) {
  if (!source) return null;
  return (
    <div className="rounded-lg border border-border-default bg-bg-inset p-3 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-medium text-fg">{source.label}</span>
        <Badge variant={source.is_global ? "info" : "neutral"}>
          {source.is_global ? "Global" : "Workspace"}
        </Badge>
        <StatusBadge status={source.last_status} />
        <Badge variant="neutral">{source.source_mode === "pin" ? "Pinned" : "Track"}</Badge>
      </div>
      <p className="mt-1 break-all font-mono text-xs text-fg-muted">{source.repo_url}</p>
      <p className="mt-1 text-xs text-fg-muted">
        Ref <code className="font-mono">{source.ref}</code>
        {source.subdir ? (
          <>
            {" · "}Subdir <code className="font-mono">{source.subdir}</code>
          </>
        ) : null}
        {" · "}Next sync {formatDateTime(source.next_sync_at)}
      </p>
      {source.last_error ? (
        <p className="mt-2 whitespace-pre-line break-words rounded border border-danger-500/30 bg-danger-500/10 p-2 text-xs text-danger-700">
          {source.last_error}
        </p>
      ) : null}
    </div>
  );
}

function RevisionCard({
  revision,
  applying,
  rollingBack,
  onApply,
  onRollback,
}: {
  revision: SkillSourceRevisionOut;
  applying: boolean;
  rollingBack: boolean;
  onApply: (revision: SkillSourceRevisionOut) => Promise<void>;
  onRollback: (revision: SkillSourceRevisionOut) => Promise<void>;
}) {
  const [confirm, setConfirm] = useState<RevisionAction | null>(null);
  const skills = parseManifest(revision.manifest);
  const diff = parseDiff(revision.diff);
  const changes = diffCount(diff);
  const busy = applying || rollingBack;

  const run = async (action: RevisionAction) => {
    try {
      if (action === "apply") await onApply(revision);
      else await onRollback(revision);
    } finally {
      setConfirm(null);
    }
  };

  return (
    <li className="rounded-lg border border-border-default p-4">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-medium text-fg">#{revision.id}</span>
        <StatusBadge status={revision.state} toneMap={REVISION_TONES} />
        <code className="font-mono text-xs text-fg-muted">
          {revision.commit_sha ? truncateMiddle(revision.commit_sha, 10, 6) : "no commit"}
        </code>
        <span className="text-xs text-fg-faint">Created {formatDateTime(revision.created_at)}</span>
      </div>

      <div className="mt-2 grid gap-1 text-xs text-fg-muted sm:grid-cols-2">
        <span>Applied: {formatDateTime(revision.applied_at)}</span>
        <span>By: {revision.created_by ?? "-"}</span>
      </div>

      <div className="mt-3 flex flex-wrap gap-2">
        <Badge variant="neutral">
          {skills.length} {skills.length === 1 ? "skill" : "skills"}
        </Badge>
        <Badge variant="neutral">{manifestFileCount(skills)} files</Badge>
        <Badge variant="neutral">{formatFileSize(manifestBytes(skills))}</Badge>
        {diff.added.length > 0 ? <Badge variant="success">+{diff.added.length} added</Badge> : null}
        {diff.updated.length > 0 ? (
          <Badge variant="warning">~{diff.updated.length} updated</Badge>
        ) : null}
        {diff.removed.length > 0 ? (
          <Badge variant="danger">-{diff.removed.length} removed</Badge>
        ) : null}
        {changes === 0 ? <Badge variant="neutral">No catalog changes</Badge> : null}
      </div>

      {skills.length > 0 ? (
        <div className="mt-3">
          <p className="text-xs font-medium text-fg-muted">Manifest</p>
          <ul className="mt-1 flex flex-col gap-1 text-xs text-fg-muted">
            {skills.map((skill) => (
              <li key={`${skill.name}-${skill.path ?? ""}`} className="break-words">
                <code className="font-mono text-fg">{skill.name}</code>
                {skill.path ? (
                  <>
                    {" "}
                    at <code className="font-mono">{skill.path}</code>
                  </>
                ) : null}
                {" · "}
                {skill.files.length} files
                {skill.version ? (
                  <>
                    {" "}
                    · <code className="font-mono">{truncateMiddle(skill.version, 8, 4)}</code>
                  </>
                ) : null}
              </li>
            ))}
          </ul>
        </div>
      ) : null}

      {changes > 0 ? (
        <div className="mt-3 grid gap-1 text-xs text-fg-muted">
          {diff.added.length > 0 ? (
            <p className="break-words">
              <span className="font-medium text-fg">Added:</span> {diff.added.join(", ")}
            </p>
          ) : null}
          {diff.updated.length > 0 ? (
            <p className="break-words">
              <span className="font-medium text-fg">Updated:</span> {diff.updated.join(", ")}
            </p>
          ) : null}
          {diff.removed.length > 0 ? (
            <p className="break-words">
              <span className="font-medium text-fg">Removed:</span> {diff.removed.join(", ")}
            </p>
          ) : null}
        </div>
      ) : null}

      {revision.error ? (
        <p className="mt-3 whitespace-pre-line break-words rounded border border-danger-500/30 bg-danger-500/10 p-2 text-xs text-danger-700">
          {revision.error}
        </p>
      ) : null}

      {revision.state === "staged" || revision.state === "applied" ? (
        <div className="mt-3">
          {confirm ? (
            <div
              role="alertdialog"
              aria-label={confirm === "apply" ? "Confirm apply" : "Confirm rollback"}
              className="rounded-lg border border-warning-500/40 bg-warning-50/10 p-3"
            >
              <p className="text-sm text-fg">
                {confirm === "apply"
                  ? `Apply revision #${revision.id}? Its ${skills.length} skills replace the current source snapshot in the served catalog.`
                  : `Roll back to revision #${revision.id}? Newer applied changes from this source are replaced.`}
              </p>
              <div className="mt-2 flex justify-end gap-2">
                <Button
                  size="sm"
                  variant="secondary"
                  disabled={busy}
                  onClick={() => setConfirm(null)}
                >
                  Cancel
                </Button>
                <Button
                  size="sm"
                  variant={confirm === "rollback" ? "danger" : "primary"}
                  loading={busy}
                  onClick={() => void run(confirm)}
                >
                  {confirm === "apply" ? "Apply revision" : "Roll back"}
                </Button>
              </div>
            </div>
          ) : (
            <div className="flex justify-end gap-2">
              {revision.state === "staged" ? (
                <Button size="sm" onClick={() => setConfirm("apply")}>
                  Apply staged revision
                </Button>
              ) : (
                <Button size="sm" variant="secondary" onClick={() => setConfirm("rollback")}>
                  Roll back to this revision
                </Button>
              )}
            </div>
          )}
        </div>
      ) : null}
    </li>
  );
}

export function SkillSourceHistoryDialog({
  source,
  revisions,
  loading,
  error,
  onRetry,
  syncing,
  onSync,
  applyingId,
  rollingBackId,
  onApply,
  onRollback,
  onClose,
}: {
  source: SkillSourceOut | null | undefined;
  revisions: SkillSourceRevisionOut[] | undefined;
  loading: boolean;
  error: unknown;
  onRetry: () => void;
  syncing: boolean;
  onSync: () => Promise<void>;
  applyingId: number | null;
  rollingBackId: number | null;
  onApply: (revision: SkillSourceRevisionOut) => Promise<void>;
  onRollback: (revision: SkillSourceRevisionOut) => Promise<void>;
  onClose: () => void;
}) {
  return (
    <Dialog
      open
      onOpenChange={(open) => !open && onClose()}
      title="Source history"
      maxWidth="max-w-4xl"
      description="Every sync writes an immutable revision. Staged revisions wait for review; applied revisions can be rolled back."
      footer={
        <div className="flex justify-end gap-2">
          <Button variant="secondary" onClick={onClose}>
            Done
          </Button>
          <Button loading={syncing} onClick={() => void onSync()}>
            Sync now
          </Button>
        </div>
      }
    >
      <div className="flex flex-col gap-4">
        <SourceSummary source={source} />
        {error ? (
          <ApiErrorView error={error} title="Could not load revisions" onRetry={onRetry} />
        ) : loading ? (
          <LoadingSpinner />
        ) : !revisions || revisions.length === 0 ? (
          <EmptyState
            title="No revisions yet"
            description="Run a sync to fetch this source and record its first revision."
          />
        ) : (
          <ul className="flex flex-col gap-3">
            {revisions.map((revision) => (
              <RevisionCard
                key={revision.id}
                revision={revision}
                applying={applyingId === revision.id}
                rollingBack={rollingBackId === revision.id}
                onApply={onApply}
                onRollback={onRollback}
              />
            ))}
          </ul>
        )}
      </div>
    </Dialog>
  );
}
