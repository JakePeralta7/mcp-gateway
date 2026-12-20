/** Safe renderers for the untyped manifest/diff JSON on source revisions. */

export interface SkillManifestFile {
  path: string;
  size: number | null;
}

export interface SkillManifestSkill {
  name: string;
  version: string | null;
  path: string | null;
  files: SkillManifestFile[];
}

export interface SourceDiff {
  added: string[];
  updated: string[];
  removed: string[];
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function asString(value: unknown): string | null {
  return typeof value === "string" && value.length > 0 ? value : null;
}

function asNumber(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

/** Parse the manifest list, dropping anything that is not a named skill. */
export function parseManifest(manifest: unknown): SkillManifestSkill[] {
  if (!Array.isArray(manifest)) return [];
  return manifest.flatMap((item) => {
    if (!isRecord(item)) return [];
    const name = asString(item.name);
    if (!name) return [];
    const files = Array.isArray(item.files)
      ? item.files.flatMap((file) => {
          if (!isRecord(file)) return [];
          const path = asString(file.path);
          if (!path) return [];
          return [{ path, size: asNumber(file.size) }];
        })
      : [];
    return [{ name, version: asString(item.version), path: asString(item.path), files }];
  });
}

/** Parse the planner diff into three string lists. */
export function parseDiff(diff: unknown): SourceDiff {
  const record = isRecord(diff) ? diff : {};
  const list = (key: keyof SourceDiff): string[] => {
    const value = record[key];
    return Array.isArray(value)
      ? value.filter((item): item is string => typeof item === "string")
      : [];
  };
  return { added: list("added"), updated: list("updated"), removed: list("removed") };
}

export function diffCount(diff: SourceDiff): number {
  return diff.added.length + diff.updated.length + diff.removed.length;
}

export function manifestFileCount(skills: SkillManifestSkill[]): number {
  return skills.reduce((total, skill) => total + skill.files.length, 0);
}

export function manifestBytes(skills: SkillManifestSkill[]): number {
  return skills.reduce(
    (total, skill) => total + skill.files.reduce((sum, file) => sum + (file.size ?? 0), 0),
    0,
  );
}
