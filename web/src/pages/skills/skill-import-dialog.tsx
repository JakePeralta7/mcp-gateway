import { Button } from "@ui/ui/Button";
import { Dialog } from "@ui/ui/Dialog";
import { FileDropZone } from "@ui/ui/FileDropZone";
import { FileTree, formatFileSize } from "@ui/ui/FileTree";
import { FormSection } from "@ui/ui/Form";
import { Field, Input, Select, Textarea } from "@ui/ui/FormField";
import { Switch } from "@ui/ui/Switch";
import { useRef, useState } from "react";
import type { SkillCatalogEntryIn } from "../../api/skills";
import type { WorkspaceOut } from "../../api/types";
import {
  readSkillFolder,
  readSkillZip,
  type SkillBundle,
  skillBodyFromBundle,
} from "./skill-bundle";

const SKILL_FILE = "SKILL.md";

export function SkillImportDialog({
  defaultWorkspaceId,
  workspaces,
  pending,
  onClose,
  onImport,
}: {
  defaultWorkspaceId: number | null;
  workspaces: WorkspaceOut[];
  pending: boolean;
  onClose: () => void;
  onImport: (body: SkillCatalogEntryIn) => Promise<void>;
}) {
  const folderInput = useRef<HTMLInputElement>(null);
  const [sourceName, setSourceName] = useState<string | null>(null);
  const [bundle, setBundle] = useState<SkillBundle | null>(null);
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [workspaceId, setWorkspaceId] = useState<number>(defaultWorkspaceId ?? 0);
  const [isGlobal, setIsGlobal] = useState(false);
  const [enabled, setEnabled] = useState(true);
  const [selectedPath, setSelectedPath] = useState<string | null>(SKILL_FILE);
  const [error, setError] = useState<string | null>(null);
  const [parsing, setParsing] = useState(false);

  const loadBundle = (source: string, nextBundle: SkillBundle) => {
    setSourceName(source);
    setBundle(nextBundle);
    setName(nextBundle.name);
    setDescription(nextBundle.description);
    setSelectedPath(SKILL_FILE);
    setError(null);
    if (nextBundle.errors.length > 0) setError(nextBundle.errors.join("\n"));
  };

  const importZip = async (file: File) => {
    setParsing(true);
    try {
      loadBundle(file.name, await readSkillZip(file));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not read the ZIP file.");
    } finally {
      setParsing(false);
    }
  };

  const importFolder = async (files: FileList | null) => {
    if (!files || files.length === 0) return;
    setParsing(true);
    try {
      loadBundle(
        files[0].webkitRelativePath.split("/")[0] || "folder",
        await readSkillFolder(Array.from(files)),
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not read the folder.");
    } finally {
      setParsing(false);
      if (folderInput.current) folderInput.current.value = "";
    }
  };

  const reset = () => {
    setSourceName(null);
    setBundle(null);
    setName("");
    setDescription("");
    setSelectedPath(SKILL_FILE);
    setError(null);
  };

  const submit = async () => {
    if (!bundle) return;
    if (workspaceId <= 0) {
      setError("Choose the owner workspace.");
      return;
    }
    if (!name.trim() || !description.trim()) {
      setError("Name and description are required.");
      return;
    }
    if (bundle.errors.length > 0) {
      setError(bundle.errors.join("\n"));
      return;
    }
    setError(null);
    try {
      await onImport(
        skillBodyFromBundle(
          bundle,
          name.trim(),
          description.trim(),
          workspaceId,
          isGlobal,
          enabled,
        ),
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not import the skill.");
    }
  };

  const treeFiles = bundle
    ? [
        { path: SKILL_FILE, size: new TextEncoder().encode(bundle.manifest).byteLength },
        ...bundle.files.map((file) => ({
          path: file.path,
          size: new TextEncoder().encode(file.content).byteLength,
        })),
      ]
    : [];
  const totalBytes = treeFiles.reduce((sum, file) => sum + (file.size ?? 0), 0);
  const preview =
    selectedPath === SKILL_FILE
      ? (bundle?.manifest ?? "")
      : (bundle?.files.find((file) => file.path === selectedPath)?.content ?? "");

  return (
    <Dialog
      open
      onOpenChange={(open) => !open && onClose()}
      title="Import skill"
      maxWidth="max-w-4xl"
      description="Upload a skill directory as a ZIP, or choose a folder. Its files are reviewed before saving."
      footer={
        <div className="flex justify-end gap-2">
          <Button variant="secondary" onClick={onClose} disabled={pending}>
            Cancel
          </Button>
          <Button onClick={() => void submit()} loading={pending} disabled={!bundle || parsing}>
            Import skill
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
          {bundle ? (
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border-default p-3 text-sm">
              <span className="min-w-0 truncate text-fg">{sourceName}</span>
              <Button size="sm" variant="secondary" onClick={reset} disabled={pending}>
                Choose another
              </Button>
            </div>
          ) : (
            <div className="flex flex-col gap-3">
              <FileDropZone
                accept=".zip,application/zip"
                title="Drop a skill ZIP here or click to browse"
                hint=".zip only · up to 16 MiB · 512 files · SKILL.md required"
                maxSizeBytes={16 * 1024 * 1024}
                onFiles={(files) => void importZip(files[0])}
                onReject={(file, reason) =>
                  setError(
                    reason === "size"
                      ? `${file.name} is larger than 16 MiB.`
                      : `${file.name} is not a ZIP file.`,
                  )
                }
                disabled={parsing}
              />
              <div className="flex items-center gap-3">
                <span className="text-xs text-fg-faint">or</span>
                <Button
                  size="sm"
                  variant="secondary"
                  disabled={parsing}
                  onClick={() => folderInput.current?.click()}
                >
                  Choose a folder
                </Button>
                <input
                  ref={folderInput}
                  type="file"
                  multiple
                  className="hidden"
                  {...({ webkitdirectory: "" } as Record<string, string>)}
                  onChange={(event) => void importFolder(event.target.files)}
                />
              </div>
            </div>
          )}
        </FormSection>

        {bundle ? (
          <>
            {bundle.warnings.length > 0 ? (
              <ul className="list-disc space-y-1 rounded-lg border border-border-default bg-bg-inset p-3 text-xs text-fg-muted">
                {bundle.warnings.map((warning) => (
                  <li key={warning}>{warning}</li>
                ))}
              </ul>
            ) : null}

            <FormSection title="Skill details">
              <div className="grid gap-3 md:grid-cols-2">
                <Field
                  label="Name"
                  htmlFor="import-skill-name"
                  hint="Kebab-case; updates SKILL.md frontmatter"
                >
                  <Input
                    id="import-skill-name"
                    value={name}
                    disabled={pending}
                    onChange={(event) => setName(event.target.value)}
                  />
                </Field>
                <Field
                  label="Workspace"
                  htmlFor="import-skill-workspace"
                  hint="Owner workspace; global visibility is set separately"
                >
                  <Select
                    id="import-skill-workspace"
                    value={workspaceId > 0 ? String(workspaceId) : ""}
                    disabled={pending}
                    onChange={(event) => setWorkspaceId(Number(event.target.value) || 0)}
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
              <Field label="Description" htmlFor="import-skill-description">
                <Input
                  id="import-skill-description"
                  value={description}
                  disabled={pending}
                  onChange={(event) => setDescription(event.target.value)}
                />
              </Field>
              <div className="grid gap-2 md:grid-cols-2">
                <div className="flex items-center justify-between gap-3 rounded-lg border border-border-default px-3 py-2 text-sm">
                  Enabled
                  <Switch
                    aria-label="Enabled"
                    checked={enabled}
                    disabled={pending}
                    onCheckedChange={setEnabled}
                  />
                </div>
                <div className="flex items-center justify-between gap-3 rounded-lg border border-border-default px-3 py-2 text-sm">
                  Global
                  <Switch
                    aria-label="Global"
                    checked={isGlobal}
                    disabled={pending}
                    onCheckedChange={setIsGlobal}
                  />
                </div>
              </div>
              <p className="text-xs text-fg-faint">
                Global skills appear in the global catalog and every workspace catalog; the owner
                workspace still controls access.
              </p>
            </FormSection>

            <FormSection
              title="Included files"
              action={
                <span className="text-xs text-fg-muted">
                  {treeFiles.length} files · {formatFileSize(totalBytes)}
                </span>
              }
            >
              <div className="grid gap-3 md:grid-cols-[minmax(0,1fr)_minmax(0,1.2fr)]">
                <FileTree
                  files={treeFiles}
                  selectedPath={selectedPath ?? undefined}
                  onSelect={(file) => setSelectedPath(file.path)}
                  onRemove={(file) => {
                    if (file.path === SKILL_FILE) return;
                    setBundle((current) =>
                      current
                        ? {
                            ...current,
                            files: current.files.filter((item) => item.path !== file.path),
                          }
                        : current,
                    );
                    if (selectedPath === file.path) setSelectedPath(SKILL_FILE);
                  }}
                  className="max-h-72 overflow-y-auto rounded-lg border border-border-default p-2"
                />
                <Field label="Preview" htmlFor="import-file-preview">
                  <Textarea
                    id="import-file-preview"
                    readOnly
                    value={preview}
                    className="h-72 font-mono text-xs"
                    spellCheck={false}
                  />
                </Field>
              </div>
            </FormSection>
          </>
        ) : null}
      </div>
    </Dialog>
  );
}
