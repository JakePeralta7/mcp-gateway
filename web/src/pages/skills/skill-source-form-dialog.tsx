import { Button } from "@ui/ui/Button";
import { Dialog } from "@ui/ui/Dialog";
import { FormSection } from "@ui/ui/Form";
import { Field, Input, Select } from "@ui/ui/FormField";
import { Switch } from "@ui/ui/Switch";
import { useEffect, useState } from "react";
import { formatApiError } from "../../api/errors";
import type { SkillSourceIn, SkillSourceOut, SkillSourceUpdate } from "../../api/skills";
import type { WorkspaceOut } from "../../api/types";

const SHA40 = /^[0-9a-f]{40}$/;
export const MIN_INTERVAL_MINUTES = 5;

export interface SourceDraft {
  workspaceId: number;
  isGlobal: boolean;
  label: string;
  repoUrl: string;
  ref: string;
  sourceMode: "track" | "pin";
  subdir: string;
  intervalMinutes: string;
  autoApply: boolean;
  enabled: boolean;
  credential: string;
}

export function blankDraft(defaultWorkspaceId: number | null): SourceDraft {
  return {
    workspaceId: defaultWorkspaceId ?? 0,
    isGlobal: false,
    label: "",
    repoUrl: "",
    ref: "main",
    sourceMode: "track",
    subdir: "",
    intervalMinutes: "",
    autoApply: false,
    enabled: true,
    credential: "",
  };
}

export function toDraft(source: SkillSourceOut): SourceDraft {
  return {
    workspaceId: source.workspace_id,
    isGlobal: source.is_global,
    label: source.label,
    repoUrl: source.repo_url,
    ref: source.ref,
    sourceMode: source.source_mode === "pin" ? "pin" : "track",
    subdir: source.subdir,
    intervalMinutes: String(
      Math.max(MIN_INTERVAL_MINUTES, Math.round(source.schedule_seconds / 60)),
    ),
    autoApply: source.auto_apply,
    enabled: source.enabled,
    credential: "",
  };
}

export function validateRepoUrl(value: string): string | null {
  let url: URL;
  try {
    url = new URL(value.trim());
  } catch {
    return "Enter an absolute repository URL.";
  }
  if (url.protocol !== "https:") return "The repository URL must use HTTPS.";
  if (url.username || url.password) {
    return "Remove embedded credentials from the URL; use the token field instead.";
  }
  if (url.search || url.hash)
    return "Remove the query string and fragment from the repository URL.";
  if (!url.hostname) return "The repository URL must name a host.";
  return null;
}

export function validateDraft(draft: SourceDraft): string | null {
  if (draft.workspaceId <= 0) return "Choose the owner workspace.";
  const label = draft.label.trim();
  if (!label) return "Label is required.";
  if (label.length > 100) return "Label must be 100 characters or fewer.";
  const urlError = validateRepoUrl(draft.repoUrl);
  if (urlError) return urlError;
  const ref = draft.ref.trim();
  if (!ref) return "Ref is required.";
  if (draft.sourceMode === "pin" && !SHA40.test(ref)) {
    return "Pin mode requires a full 40-character lowercase commit SHA as the ref.";
  }
  const subdir = draft.subdir.trim().replace(/^\/+|\/+$/g, "");
  if (subdir.length > 500) return "Subdirectory must be 500 characters or fewer.";
  const subdirParts = subdir ? subdir.split("/") : [];
  if (subdirParts.some((part) => part === "" || part === "." || part === "..")) {
    return "Subdirectory must be a relative path without empty, . or .. segments.";
  }
  if (draft.intervalMinutes.trim()) {
    const minutes = Number(draft.intervalMinutes);
    if (!Number.isFinite(minutes) || minutes < MIN_INTERVAL_MINUTES) {
      return `Sync interval must be at least ${MIN_INTERVAL_MINUTES} minutes, or blank for the configured default.`;
    }
  }
  return null;
}

function scheduleSeconds(draft: SourceDraft): number | null {
  return draft.intervalMinutes.trim() ? Math.round(Number(draft.intervalMinutes) * 60) : null;
}

export function SkillSourceFormDialog({
  source,
  defaultWorkspaceId,
  workspaces,
  pending,
  onClose,
  onCreate,
  onUpdate,
}: {
  source: SkillSourceOut | null;
  defaultWorkspaceId: number | null;
  workspaces: WorkspaceOut[];
  pending: boolean;
  onClose: () => void;
  onCreate: (body: SkillSourceIn) => Promise<void>;
  onUpdate: (id: number, body: SkillSourceUpdate) => Promise<void>;
}) {
  const [draft, setDraft] = useState<SourceDraft>(() =>
    source ? toDraft(source) : blankDraft(defaultWorkspaceId),
  );
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setDraft(source ? toDraft(source) : blankDraft(defaultWorkspaceId));
    setError(null);
  }, [source, defaultWorkspaceId]);

  const set = <K extends keyof SourceDraft>(key: K, value: SourceDraft[K]) =>
    setDraft((prev) => ({ ...prev, [key]: value }));

  const submit = async () => {
    setError(null);
    const problem = validateDraft(draft);
    if (problem) {
      setError(problem);
      return;
    }
    try {
      if (source) {
        const body: SkillSourceUpdate = {
          label: draft.label.trim(),
          repo_url: draft.repoUrl.trim(),
          ref: draft.ref.trim(),
          source_mode: draft.sourceMode,
          subdir: draft.subdir.trim().replace(/^\/+|\/+$/g, ""),
          schedule_seconds: scheduleSeconds(draft),
          auto_apply: draft.autoApply,
          enabled: draft.enabled,
        };
        if (draft.credential) body.credential = draft.credential;
        await onUpdate(source.id, body);
      } else {
        await onCreate({
          workspace_id: draft.workspaceId,
          is_global: draft.isGlobal,
          label: draft.label.trim(),
          repo_url: draft.repoUrl.trim(),
          ref: draft.ref.trim(),
          source_mode: draft.sourceMode,
          subdir: draft.subdir.trim().replace(/^\/+|\/+$/g, ""),
          credential: draft.credential ? draft.credential : null,
          schedule_seconds: scheduleSeconds(draft),
          auto_apply: draft.autoApply,
          enabled: draft.enabled,
        });
      }
    } catch (err) {
      const { message, detail } = formatApiError(err);
      setError(detail ? `${message}\n${detail}` : message);
    }
  };

  return (
    <Dialog
      open
      onOpenChange={(open) => !open && onClose()}
      title={source ? `Edit source ${source.label}` : "New git source"}
      maxWidth="max-w-3xl"
      description="The gateway fetches this repository, validates every SKILL.md bundle and syncs them into the hosted catalog."
      footer={
        <div className="flex justify-end gap-2">
          <Button variant="secondary" onClick={onClose} disabled={pending}>
            Cancel
          </Button>
          <Button onClick={() => void submit()} loading={pending}>
            {source ? "Save changes" : "Create source"}
          </Button>
        </div>
      }
    >
      <div className="flex flex-col gap-5">
        {error ? (
          <div
            role="alert"
            className="whitespace-pre-line rounded-lg border border-danger-500/40 bg-danger-500/10 p-3 text-sm text-danger-700"
          >
            {error}
          </div>
        ) : null}

        <FormSection title="Source">
          <div className="grid gap-3 md:grid-cols-2">
            <Field
              label="Workspace"
              htmlFor="source-workspace"
              hint={
                source
                  ? "Fixed after creation"
                  : "Owner workspace; Global visibility is set separately"
              }
            >
              <Select
                id="source-workspace"
                value={draft.workspaceId > 0 ? String(draft.workspaceId) : ""}
                disabled={pending || source !== null}
                onChange={(e) => set("workspaceId", Number(e.target.value) || 0)}
              >
                <option value="" disabled>
                  Select a workspace
                </option>
                {workspaces.map((workspace) => (
                  <option key={workspace.id} value={workspace.id}>
                    {workspace.name}
                  </option>
                ))}
              </Select>
            </Field>
            <div className="flex items-center justify-between gap-3 self-end rounded-lg border border-border-default px-3 py-2 text-sm">
              Global
              <Switch
                aria-label="Global"
                checked={draft.isGlobal}
                disabled={pending || source !== null}
                onCheckedChange={(checked) => set("isGlobal", checked)}
              />
            </div>
          </div>
          <Field label="Label" htmlFor="source-label" hint="Shown in the source list and history">
            <Input
              id="source-label"
              value={draft.label}
              placeholder="ecosystem-skills"
              disabled={pending}
              onChange={(e) => set("label", e.target.value)}
            />
          </Field>
          <Field
            label="Repository URL"
            htmlFor="source-repo-url"
            hint="HTTPS only. Never put a token in the URL; use the credential field below."
          >
            <Input
              id="source-repo-url"
              value={draft.repoUrl}
              placeholder="https://github.com/owner/skills.git"
              disabled={pending}
              spellCheck={false}
              onChange={(e) => set("repoUrl", e.target.value)}
            />
          </Field>
          <div className="grid gap-3 md:grid-cols-2">
            <Field
              label="Ref"
              htmlFor="source-ref"
              hint={
                draft.sourceMode === "pin" ? "Full 40-character commit SHA" : "Branch, tag or SHA"
              }
            >
              <Input
                id="source-ref"
                value={draft.ref}
                placeholder={draft.sourceMode === "pin" ? "a".repeat(40) : "main"}
                disabled={pending}
                spellCheck={false}
                onChange={(e) => set("ref", e.target.value)}
              />
            </Field>
            <Field label="Mode" htmlFor="source-mode">
              <Select
                id="source-mode"
                value={draft.sourceMode}
                disabled={pending}
                onChange={(e) => set("sourceMode", e.target.value === "pin" ? "pin" : "track")}
              >
                <option value="track">Track ref</option>
                <option value="pin">Pin commit</option>
              </Select>
            </Field>
          </div>
          <Field
            label="Subdirectory"
            htmlFor="source-subdir"
            hint="Optional path inside the repository to search for SKILL.md bundles; blank is the repository root."
          >
            <Input
              id="source-subdir"
              value={draft.subdir}
              placeholder="skills"
              disabled={pending}
              spellCheck={false}
              onChange={(e) => set("subdir", e.target.value)}
            />
          </Field>
        </FormSection>

        <FormSection title="Sync">
          <Field
            label="Interval (minutes)"
            htmlFor="source-interval"
            hint={`Minimum ${MIN_INTERVAL_MINUTES} minutes. Blank uses the configured default interval.`}
          >
            <Input
              id="source-interval"
              type="number"
              min={MIN_INTERVAL_MINUTES}
              step={1}
              value={draft.intervalMinutes}
              placeholder="60"
              disabled={pending}
              onChange={(e) => set("intervalMinutes", e.target.value)}
            />
          </Field>
          <div className="grid gap-2 md:grid-cols-2">
            <div className="flex items-center justify-between gap-3 rounded-lg border border-border-default px-3 py-2 text-sm">
              <span>
                Auto-apply
                <span className="block text-xs text-fg-faint">Off stages each sync for review</span>
              </span>
              <Switch
                aria-label="Auto-apply"
                checked={draft.autoApply}
                disabled={pending}
                onCheckedChange={(checked) => set("autoApply", checked)}
              />
            </div>
            <div className="flex items-center justify-between gap-3 rounded-lg border border-border-default px-3 py-2 text-sm">
              <span>
                Enabled
                <span className="block text-xs text-fg-faint">Scheduled and manual syncs</span>
              </span>
              <Switch
                aria-label="Enabled"
                checked={draft.enabled}
                disabled={pending}
                onCheckedChange={(checked) => set("enabled", checked)}
              />
            </div>
          </div>
          <p className="text-xs text-fg-faint">
            Review-first is the default: a sync records a staged revision with a diff and manifest,
            and nothing reaches the served catalog until an admin applies it. Enabling a source
            never enables individual skills.
          </p>
        </FormSection>

        <FormSection title="Credential">
          {source?.credential_hint ? (
            <p className="text-sm text-fg-muted">
              Stored token: <code className="font-mono text-xs">{source.credential_hint}</code>
            </p>
          ) : (
            <p className="text-sm text-fg-muted">No token stored for this source.</p>
          )}
          <Field
            label={source ? "Replace token" : "Access token"}
            htmlFor="source-credential"
            hint="Write-only. It is encrypted at rest and never shown again; leave blank to keep the stored token."
          >
            <Input
              id="source-credential"
              type="password"
              autoComplete="new-password"
              value={draft.credential}
              placeholder={
                source?.credential_hint
                  ? "Leave blank to keep the stored token"
                  : "Optional for public repositories"
              }
              disabled={pending}
              onChange={(e) => set("credential", e.target.value)}
            />
          </Field>
        </FormSection>
      </div>
    </Dialog>
  );
}
