import { Button } from "@ui/ui/Button";
import { Dialog } from "@ui/ui/Dialog";
import { FileTree, formatFileSize } from "@ui/ui/FileTree";
import { FormSection, RemoveButton } from "@ui/ui/Form";
import { Field, Input, Select, Textarea } from "@ui/ui/FormField";
import { Switch } from "@ui/ui/Switch";
import { Plus } from "lucide-react";
import { useEffect, useState } from "react";
import { formatApiError } from "../../api/errors";
import type { SkillCatalogEntryIn, SkillCatalogEntryOut } from "../../api/skills";
import type { WorkspaceOut } from "../../api/types";

const NAME_PATTERN = /^[a-z0-9]+(?:-[a-z0-9]+)*$/;
const FRONTMATTER_PATTERN = /^---[ \t]*\r?\n[\s\S]*?\r?\n---[ \t]*(?:\r?\n|$)/;
const SKILL_FILE = "SKILL.md";

const TEMPLATE = `---
name: my-skill
description: What this skill is for
---

# My skill

Step-by-step instructions for when this skill is used.
`;

function blankDraft(workspaceId: number | null): SkillCatalogEntryIn {
  return {
    workspace_id: workspaceId ?? 0,
    is_global: false,
    name: "",
    description: "",
    manifest: TEMPLATE,
    files: [],
    enabled: true,
  };
}

/** Copy only writable fields; GET-only metadata and inline SKILL.md are excluded. */
function toDraft(entry: SkillCatalogEntryOut): SkillCatalogEntryIn {
  return {
    workspace_id: entry.workspace_id,
    is_global: entry.is_global,
    name: entry.name,
    description: entry.description,
    manifest: entry.manifest,
    files: entry.files
      .filter((file) => file.path !== SKILL_FILE)
      .map((file) => ({ path: file.path, content: file.content })),
    enabled: entry.enabled,
  };
}

function describeError(err: unknown): string {
  const { message, detail } = formatApiError(err);
  return detail ? `${message}\n${detail}` : message;
}

export function SkillFormDialog({
  entry,
  defaultWorkspaceId,
  workspaces,
  pending,
  onClose,
  onSave,
}: {
  entry: SkillCatalogEntryOut | null;
  defaultWorkspaceId: number | null;
  workspaces: WorkspaceOut[];
  pending: boolean;
  onClose: () => void;
  onSave: (body: SkillCatalogEntryIn) => Promise<void>;
}) {
  const [draft, setDraft] = useState<SkillCatalogEntryIn>(() =>
    entry ? toDraft(entry) : blankDraft(defaultWorkspaceId),
  );
  const [error, setError] = useState<string | null>(null);
  const [selectedIndex, setSelectedIndex] = useState(-1);

  useEffect(() => {
    setDraft(entry ? toDraft(entry) : blankDraft(defaultWorkspaceId));
    setSelectedIndex(-1);
    setError(null);
  }, [entry, defaultWorkspaceId]);

  const set = <K extends keyof SkillCatalogEntryIn>(key: K, value: SkillCatalogEntryIn[K]) =>
    setDraft((prev) => ({ ...prev, [key]: value }));

  const setFile = (index: number, patch: Partial<SkillCatalogEntryIn["files"][number]>) =>
    setDraft((prev) => ({
      ...prev,
      files: prev.files.map((file, i) => (i === index ? { ...file, ...patch } : file)),
    }));

  const validate = (): string | null => {
    const name = draft.name.trim();
    const description = draft.description.trim();
    if (draft.workspace_id <= 0) return "Choose the owner workspace.";
    if (!name) return "Name is required.";
    if (!NAME_PATTERN.test(name) || name.length > 64) {
      return "Name must be 1-64 lowercase letters, digits and single hyphens (kebab-case).";
    }
    if (!description) return "Description is required.";
    if (description.length > 1024) return "Description must be 1024 characters or fewer.";
    if (!FRONTMATTER_PATTERN.test(draft.manifest)) {
      return "SKILL.md must begin with YAML frontmatter delimited by --- lines.";
    }
    const seen = new Set<string>();
    for (const file of draft.files) {
      const path = file.path.trim();
      if (!path) return "Every additional file needs a path.";
      if (path === SKILL_FILE) return "SKILL.md is the manifest and cannot be added as a file.";
      if (seen.has(path)) return `Duplicate file path: ${path}`;
      seen.add(path);
    }
    return null;
  };

  const submit = async () => {
    setError(null);
    const problem = validate();
    if (problem) {
      setError(problem);
      return;
    }
    try {
      await onSave({
        ...draft,
        name: draft.name.trim(),
        description: draft.description.trim(),
        files: draft.files.map((file) => ({ path: file.path.trim(), content: file.content })),
      });
    } catch (err) {
      setError(describeError(err));
    }
  };

  return (
    <Dialog
      open
      onOpenChange={(open) => !open && onClose()}
      title={entry ? `Edit skill ${entry.name}` : "New skill"}
      maxWidth="max-w-4xl"
      footer={
        <div className="flex justify-end gap-2">
          <Button variant="secondary" onClick={onClose} disabled={pending}>
            Cancel
          </Button>
          <Button onClick={() => void submit()} loading={pending}>
            {entry ? "Save changes" : "Create skill"}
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

        <FormSection title="Identity">
          <div className="grid gap-3 md:grid-cols-2">
            <Field
              label="Name"
              htmlFor="skill-name"
              hint="Kebab-case; must match the name in SKILL.md frontmatter"
            >
              <Input
                id="skill-name"
                value={draft.name}
                placeholder="code-review"
                disabled={pending}
                onChange={(e) => set("name", e.target.value)}
              />
            </Field>
            <Field
              label="Workspace"
              htmlFor="skill-workspace"
              hint={
                entry
                  ? "Fixed after creation; delete and recreate to move a skill"
                  : "Owner workspace; global visibility is set separately"
              }
            >
              <Select
                id="skill-workspace"
                value={draft.workspace_id > 0 ? String(draft.workspace_id) : ""}
                disabled={pending || entry !== null}
                onChange={(e) => set("workspace_id", Number(e.target.value) || 0)}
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
          </div>
          <Field
            label="Description"
            htmlFor="skill-description"
            hint="Must match the description in SKILL.md frontmatter"
          >
            <Input
              id="skill-description"
              value={draft.description}
              placeholder="Short summary of what this skill does"
              disabled={pending}
              onChange={(e) => set("description", e.target.value)}
            />
          </Field>
          <div className="grid gap-2 md:grid-cols-2">
            <div className="flex items-center justify-between gap-3 rounded-lg border border-border-default px-3 py-2 text-sm">
              Enabled
              <Switch
                aria-label="Enabled"
                checked={draft.enabled}
                disabled={pending}
                onCheckedChange={(checked) => set("enabled", checked)}
              />
            </div>
            <div className="flex items-center justify-between gap-3 rounded-lg border border-border-default px-3 py-2 text-sm">
              Global
              <Switch
                aria-label="Global"
                checked={draft.is_global}
                disabled={pending || entry !== null}
                onCheckedChange={(checked) => set("is_global", checked)}
              />
            </div>
          </div>
          <p className="text-xs text-fg-faint">
            Global skills appear in the global catalog and every workspace catalog; the owner
            workspace still controls access. Disabled skills stop serving index.json and files until
            you enable them again. Owner and Global are fixed after creation; delete and recreate a
            skill to move it.
          </p>
        </FormSection>

        <FormSection title="SKILL.md manifest">
          <Field
            label="Manifest"
            htmlFor="skill-manifest"
            hint="YAML frontmatter with name and description, then Markdown instructions"
          >
            <Textarea
              id="skill-manifest"
              className="h-64 font-mono text-xs"
              value={draft.manifest}
              disabled={pending}
              spellCheck={false}
              onChange={(e) => set("manifest", e.target.value)}
            />
          </Field>
        </FormSection>

        <FormSection
          title="Additional files"
          action={
            <Button
              type="button"
              size="sm"
              variant="secondary"
              disabled={pending}
              onClick={() => {
                setSelectedIndex(draft.files.length);
                set("files", [
                  ...draft.files,
                  { path: `new-file-${draft.files.length + 1}.md`, content: "" },
                ]);
              }}
            >
              <Plus className="mr-1.5 h-3.5 w-3.5" aria-hidden="true" />
              Add file
            </Button>
          }
        >
          {draft.files.length === 0 ? (
            <p className="text-xs text-fg-muted">
              No auxiliary files. The manifest alone is enough for most skills.
            </p>
          ) : (
            <div className="grid gap-3 md:grid-cols-[minmax(0,1fr)_minmax(0,1.2fr)]">
              <div className="flex flex-col gap-2">
                <FileTree
                  files={[
                    { path: SKILL_FILE, size: new TextEncoder().encode(draft.manifest).byteLength },
                    ...draft.files.map((file) => ({
                      path: file.path,
                      size: new TextEncoder().encode(file.content).byteLength,
                    })),
                  ]}
                  selectedPath={selectedIndex >= 0 ? draft.files[selectedIndex]?.path : SKILL_FILE}
                  onSelect={(file) =>
                    setSelectedIndex(
                      file.path === SKILL_FILE
                        ? -1
                        : draft.files.findIndex((item) => item.path === file.path),
                    )
                  }
                  onRemove={(file) => {
                    const index = draft.files.findIndex((item) => item.path === file.path);
                    if (index < 0) return;
                    set(
                      "files",
                      draft.files.filter((_, i) => i !== index),
                    );
                    setSelectedIndex(-1);
                  }}
                  className="max-h-72 overflow-y-auto rounded-lg border border-border-default p-2"
                />
                <p className="text-xs text-fg-faint">
                  {draft.files.length + 1} files ·{" "}
                  {formatFileSize(
                    new TextEncoder().encode(draft.manifest).byteLength +
                      draft.files.reduce(
                        (sum, file) => sum + new TextEncoder().encode(file.content).byteLength,
                        0,
                      ),
                  )}
                </p>
              </div>
              {selectedIndex >= 0 && draft.files[selectedIndex] ? (
                <div className="flex flex-col gap-2 rounded-lg border border-border-default p-3">
                  <Field
                    label="Path"
                    htmlFor={`skill-file-path-${selectedIndex}`}
                    hint="Relative path, / separators"
                  >
                    <Input
                      id={`skill-file-path-${selectedIndex}`}
                      className="font-mono text-xs"
                      value={draft.files[selectedIndex].path}
                      placeholder="references/example.md"
                      disabled={pending}
                      onChange={(e) => setFile(selectedIndex, { path: e.target.value })}
                    />
                  </Field>
                  <Field label="Content" htmlFor={`skill-file-content-${selectedIndex}`}>
                    <Textarea
                      id={`skill-file-content-${selectedIndex}`}
                      className="h-52 font-mono text-xs"
                      value={draft.files[selectedIndex].content}
                      disabled={pending}
                      spellCheck={false}
                      onChange={(e) => setFile(selectedIndex, { content: e.target.value })}
                    />
                  </Field>
                  <div className="flex justify-end">
                    <RemoveButton
                      title={`Remove ${draft.files[selectedIndex].path || `file ${selectedIndex + 1}`}`}
                      disabled={pending}
                      onClick={() => {
                        set(
                          "files",
                          draft.files.filter((_, i) => i !== selectedIndex),
                        );
                        setSelectedIndex(-1);
                      }}
                    />
                  </div>
                </div>
              ) : (
                <p className="rounded-lg border border-border-default p-3 text-xs text-fg-muted">
                  Select a file to edit its path and content, or add a new one.
                </p>
              )}
            </div>
          )}
        </FormSection>
      </div>
    </Dialog>
  );
}
