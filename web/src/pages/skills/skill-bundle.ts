import { unzipSync } from "fflate";
import type { SkillCatalogEntryIn, SkillFileIn } from "../../api/skills";

const SKILL_FILE = "SKILL.md";
const MAX_FILES = 512;
const MAX_TOTAL_BYTES = 16 * 1024 * 1024;
const MAX_PATH_LENGTH = 500;
const PATH_PATTERN = /^[A-Za-z0-9_][A-Za-z0-9._-]*(?:\/[A-Za-z0-9_][A-Za-z0-9._-]*)*$/;
const FRONTMATTER_PATTERN = /^---[ \t]*\r?\n([\s\S]*?)\r?\n---[ \t]*(?:\r?\n|$)/;

export interface SkillBundle {
  manifest: string;
  name: string;
  description: string;
  files: SkillFileIn[];
  warnings: string[];
  errors: string[];
}

interface BundleEntry {
  path: string;
  bytes: Uint8Array;
}

function frontmatterValue(block: string, key: string): string {
  const pattern = new RegExp(`^[ \\t]*${key}[ \\t]*:[ \\t]*(.*)$`, "m");
  const match = pattern.exec(block);
  if (!match) return "";
  return match[1].trim().replace(/^['"]|['"]$/g, "");
}

function decode(manifest: string): { name: string; description: string } {
  const match = FRONTMATTER_PATTERN.exec(manifest);
  if (!match) return { name: "", description: "" };
  return {
    name: frontmatterValue(match[1], "name"),
    description: frontmatterValue(match[1], "description"),
  };
}

/** Keep the manifest's frontmatter in sync with the editable review fields. */
export function rewriteSkillFrontmatter(
  manifest: string,
  name: string,
  description: string,
): string {
  const match = FRONTMATTER_PATTERN.exec(manifest);
  if (!match) return manifest;
  const lines = match[1].split(/\r?\n/);
  for (const [key, value] of [
    ["name", name],
    ["description", description],
  ] as const) {
    const pattern = new RegExp(`^[ \\t]*${key}[ \\t]*:`);
    const index = lines.findIndex((line) => pattern.test(line));
    const replacement = `${key}: ${JSON.stringify(value)}`;
    if (index >= 0) lines[index] = replacement;
    else lines.unshift(replacement);
  }
  const rest = manifest.slice(match[0].length);
  return `---\n${lines.join("\n")}\n---\n${rest}`;
}

/** Strip a single wrapping folder, as produced by zipping a skill directory. */
function stripWrapper(paths: string[]): string[] {
  const roots = new Set(paths.map((path) => path.split("/")[0]).filter(Boolean));
  if (roots.size === 1 && paths.every((path) => path.includes("/"))) {
    const wrapper = [...roots][0];
    return paths.map((path) => path.slice(wrapper.length + 1));
  }
  return paths;
}

function buildBundle(rawEntries: BundleEntry[]): SkillBundle {
  const warnings: string[] = [];
  const errors: string[] = [];
  const paths = stripWrapper(rawEntries.map((entry) => entry.path));
  const files: SkillFileIn[] = [];
  let manifest: string | null = null;
  let totalBytes = 0;

  rawEntries.forEach((entry, index) => {
    const path = paths[index].replace(/\\/g, "/").replace(/^\.?\//, "");
    const segments = path.split("/");
    if (segments.some((part) => part.startsWith(".") || part === "__MACOSX")) {
      warnings.push(`Skipped ${path}: hidden or archive metadata file`);
      return;
    }
    if (path.length > MAX_PATH_LENGTH || !PATH_PATTERN.test(path)) {
      errors.push(`Invalid file path: ${path}`);
      return;
    }
    if (path === SKILL_FILE) {
      if (manifest !== null) {
        errors.push("Bundle contains more than one SKILL.md");
        return;
      }
      totalBytes += entry.bytes.byteLength;
    } else {
      if (files.some((file) => file.path === path)) {
        errors.push(`Duplicate file path: ${path}`);
        return;
      }
      totalBytes += entry.bytes.byteLength;
    }

    let content: string;
    try {
      content = new TextDecoder("utf-8", { fatal: true }).decode(entry.bytes);
    } catch {
      warnings.push(`Skipped ${path}: binary content is not supported`);
      return;
    }
    if (path === SKILL_FILE) manifest = content;
    else files.push({ path, content });
  });

  if (manifest === null) errors.push(`No ${SKILL_FILE} found in the bundle`);
  if (files.length + 1 > MAX_FILES) errors.push(`A skill may contain at most ${MAX_FILES} files`);
  if (totalBytes > MAX_TOTAL_BYTES) errors.push("Skill contents exceed the 16 MiB limit");

  const resolvedManifest = manifest ?? "";
  const metadata = decode(resolvedManifest);
  if (resolvedManifest && (!metadata.name || !metadata.description)) {
    errors.push(`${SKILL_FILE} frontmatter needs a name and description`);
  }

  return {
    manifest: resolvedManifest,
    name: metadata.name,
    description: metadata.description,
    files: files.sort((a, b) => a.path.localeCompare(b.path)),
    warnings,
    errors,
  };
}

/** Parse a zipped skill directory (or a ZIP with SKILL.md at its root). */
export async function readSkillZip(file: File): Promise<SkillBundle> {
  let entries: Record<string, Uint8Array>;
  try {
    entries = unzipSync(new Uint8Array(await file.arrayBuffer()));
  } catch {
    return {
      manifest: "",
      name: "",
      description: "",
      files: [],
      warnings: [],
      errors: ["Could not read the ZIP file. Is it a valid archive?"],
    };
  }
  const bundleEntries = Object.entries(entries)
    .filter(([path]) => !path.endsWith("/"))
    .map(([path, bytes]) => ({ path, bytes }));
  return buildBundle(bundleEntries);
}

/** Parse files from a folder picker, using webkitRelativePath for nesting. */
export async function readSkillFolder(fileList: File[]): Promise<SkillBundle> {
  const entries: BundleEntry[] = [];
  for (const file of fileList) {
    const path = file.webkitRelativePath || file.name;
    entries.push({ path, bytes: new Uint8Array(await file.arrayBuffer()) });
  }
  return buildBundle(entries);
}

export function skillBodyFromBundle(
  bundle: SkillBundle,
  name: string,
  description: string,
  workspaceId: number,
  isGlobal: boolean,
  enabled: boolean,
): SkillCatalogEntryIn {
  return {
    workspace_id: workspaceId,
    is_global: isGlobal,
    name,
    description,
    manifest: rewriteSkillFrontmatter(bundle.manifest, name, description),
    files: bundle.files.map((file) => ({ ...file })),
    enabled,
  };
}
