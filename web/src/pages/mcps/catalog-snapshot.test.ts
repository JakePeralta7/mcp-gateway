import { describe, expect, it } from "vitest";
import type { CatalogRevisionDetailOut } from "../../api/types";
import {
  MASKED_HEADER_VALUE,
  maskSnapshotHeaders,
  SNAPSHOT_MASKING_NOTE,
  snapshotExportPayload,
  snapshotFilename,
} from "./catalog-snapshot";

const HASH = "0123456789abcdef".repeat(4);

function detail(overrides: Partial<CatalogRevisionDetailOut> = {}): CatalogRevisionDetailOut {
  return {
    id: 7,
    content_hash: HASH,
    source: "startup-sync",
    state: "staged",
    created_at: "2026-12-20T10:00:00Z",
    promoted_at: null,
    hitl_recheck_status: "pending",
    hitl_recheck_at: null,
    hitl_recheck_report: {},
    current_promoted_revision_id: 6,
    diff: {},
    preflight: { ok: true, errors: [], diff: {} },
    snapshot: [],
    ...overrides,
  } as unknown as CatalogRevisionDetailOut;
}

describe("maskSnapshotHeaders", () => {
  it("keeps header names and replaces every value with the mask marker", () => {
    const [masked] = maskSnapshotHeaders([
      {
        key: "github",
        image: "ghcr.io/example/github:1",
        headers: { Authorization: "Bearer real-secret", "X-Api-Key": "raw-key" },
      },
    ]);
    expect(masked.headers).toEqual({
      Authorization: MASKED_HEADER_VALUE,
      "X-Api-Key": MASKED_HEADER_VALUE,
    });
    // Only headers are touched.
    expect(masked.key).toBe("github");
    expect(masked.image).toBe("ghcr.io/example/github:1");
  });

  it("does not mutate the input entries or header objects", () => {
    const headers = { Authorization: "Bearer real-secret" };
    const entries = [{ key: "github", headers }];
    const before = JSON.stringify(entries);

    const masked = maskSnapshotHeaders(entries);

    expect(JSON.stringify(entries)).toBe(before);
    expect(entries[0].headers).toBe(headers);
    expect(headers.Authorization).toBe("Bearer real-secret");
    expect(masked[0]).not.toBe(entries[0]);
    expect(masked[0].headers).not.toBe(headers);
  });

  it("replaces a non-object headers value with an empty object", () => {
    const [fromArray, fromString] = maskSnapshotHeaders([
      { key: "a", headers: ["Authorization", "Bearer real-secret"] },
      { key: "b", headers: "Bearer real-secret" },
    ]);
    expect(fromArray.headers).toEqual({});
    expect(fromString.headers).toEqual({});
    expect(JSON.stringify([fromArray, fromString])).not.toContain("real-secret");
  });

  it("leaves missing and null headers untouched", () => {
    const [missing, nullHeaders] = maskSnapshotHeaders([{ key: "a" }, { key: "b", headers: null }]);
    expect("headers" in missing).toBe(false);
    expect(nullHeaders.headers).toBeNull();
  });

  it("handles an empty snapshot", () => {
    expect(maskSnapshotHeaders([])).toEqual([]);
  });
});

describe("snapshotExportPayload", () => {
  it("wraps the masked snapshot with provenance metadata", () => {
    const payload = snapshotExportPayload(
      detail({
        snapshot: [
          { key: "github", headers: { Authorization: "Bearer real-secret" } },
          { key: "plain" },
        ],
      }),
      new Date("2026-12-22T12:00:00Z"),
    );

    expect(payload).toMatchObject({
      format_version: 1,
      exported_at: "2026-12-22T12:00:00.000Z",
      revision_id: 7,
      content_hash: HASH,
      source: "startup-sync",
      state: "staged",
      promoted_at: null,
      headers_masked: true,
      masking_note: SNAPSHOT_MASKING_NOTE,
      entry_count: 2,
    });
    expect(payload.entries[0].headers).toEqual({ Authorization: MASKED_HEADER_VALUE });
    expect(JSON.stringify(payload)).not.toContain("real-secret");
  });

  it("keeps an empty snapshot downloadable with entry_count 0", () => {
    const payload = snapshotExportPayload(detail(), new Date("2026-12-22T12:00:00Z"));
    expect(payload.entry_count).toBe(0);
    expect(payload.entries).toEqual([]);
  });

  it("fails closed when the snapshot is not a list", () => {
    const malformed = {
      ...detail(),
      snapshot: { headers: { Authorization: "Bearer real-secret" } },
    } as unknown as CatalogRevisionDetailOut;
    const payload = snapshotExportPayload(malformed, new Date("2026-12-22T12:00:00Z"));
    expect(payload.entry_count).toBe(0);
    expect(payload.entries).toEqual([]);
    expect(JSON.stringify(payload)).not.toContain("real-secret");
  });
});

describe("snapshotFilename", () => {
  it("uses the revision id and the first 12 hash characters", () => {
    expect(snapshotFilename(detail())).toBe("mcp-catalog-revision-7-0123456789ab.json");
  });
});
