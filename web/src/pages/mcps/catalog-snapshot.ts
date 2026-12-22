import type { CatalogRevisionDetailOut } from "../../api/types";

/** Marker written in place of every catalog header value in an export. */
export const MASKED_HEADER_VALUE = "***";

export const SNAPSHOT_MASKING_NOTE =
  "Header values are replaced with ***. Environment defaults are unchanged.";

export type SnapshotEntry = Record<string, unknown>;

export interface CatalogSnapshotExport {
  format_version: 1;
  exported_at: string;
  revision_id: number;
  content_hash: string;
  source: string;
  state: string;
  promoted_at: string | null;
  headers_masked: true;
  masking_note: string;
  entry_count: number;
  entries: SnapshotEntry[];
}

/** True only for object literals (including null-prototype objects). */
function isPlainObject(value: unknown): value is Record<string, unknown> {
  if (value === null || typeof value !== "object") return false;
  const proto = Object.getPrototypeOf(value);
  return proto === Object.prototype || proto === null;
}

/**
 * Shallow-clones each snapshot entry and replaces every header value with the
 * mask marker, keeping the header names. The input is never mutated. Missing
 * or null headers are left untouched; a headers value that is not a plain
 * object is replaced with an empty object so an unexpected shape cannot leak
 * values.
 */
export function maskSnapshotHeaders(entries: readonly SnapshotEntry[]): SnapshotEntry[] {
  return entries.map((entry) => {
    if (!isPlainObject(entry)) return entry;
    const next: SnapshotEntry = { ...entry };
    const headers = next.headers;
    if (headers === undefined || headers === null) return next;
    if (!isPlainObject(headers)) {
      next.headers = {};
      return next;
    }
    next.headers = Object.fromEntries(
      Object.keys(headers).map((name) => [name, MASKED_HEADER_VALUE]),
    );
    return next;
  });
}

/**
 * Builds the downloadable wrapper. The snapshot is masked before it is
 * serialised, so an unmasked string never exists in memory.
 */
export function snapshotExportPayload(
  detail: CatalogRevisionDetailOut,
  exportedAt: Date = new Date(),
): CatalogSnapshotExport {
  // Fail closed: the generated type guarantees a list, but a malformed
  // response must not throw in the click handler or export raw entries.
  const snapshot = Array.isArray(detail.snapshot) ? detail.snapshot : [];
  const entries = maskSnapshotHeaders(snapshot);
  return {
    format_version: 1,
    exported_at: exportedAt.toISOString(),
    revision_id: detail.id,
    content_hash: detail.content_hash,
    source: detail.source,
    state: detail.state,
    promoted_at: detail.promoted_at ?? null,
    headers_masked: true,
    masking_note: SNAPSHOT_MASKING_NOTE,
    entry_count: entries.length,
    entries,
  };
}

/** Stable, safe filename: revision id plus a hash prefix. */
export function snapshotFilename(detail: CatalogRevisionDetailOut): string {
  return `mcp-catalog-revision-${detail.id}-${detail.content_hash.slice(0, 12)}.json`;
}
