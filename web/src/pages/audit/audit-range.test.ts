import { describe, expect, it } from "vitest";
import {
  applyTimeBounds,
  buildBaseQuery,
  normalizeQueryRows,
  parseTimeBounds,
  rangeBounds,
  stripLimitOffset,
  toggleSqlCondition,
} from "./audit-range";

const NOW_MS = 1_800_000_000_000; // fixed "now" for deterministic bounds

describe("rangeBounds", () => {
  it("derives a lower epoch bound from each preset", () => {
    expect(rangeBounds("1h", NOW_MS)).toEqual({ from: 1_800_000_000 - 3600 });
    expect(rangeBounds("24h", NOW_MS)).toEqual({ from: 1_800_000_000 - 86_400 });
    expect(rangeBounds("7d", NOW_MS)).toEqual({ from: 1_800_000_000 - 604_800 });
    expect(rangeBounds("30d", NOW_MS)).toEqual({ from: 1_800_000_000 - 2_592_000 });
  });

  it("returns no bounds for all-time, custom, and unknown ranges", () => {
    expect(rangeBounds("all", NOW_MS)).toEqual({});
    expect(rangeBounds("custom", NOW_MS)).toEqual({});
    expect(rangeBounds("nope", NOW_MS)).toEqual({});
  });
});

describe("buildBaseQuery", () => {
  it("seeds a ts-bounded SELECT and omits absent bounds", () => {
    expect(buildBaseQuery({})).toBe("SELECT * FROM audit_logs ORDER BY ts DESC");
    expect(buildBaseQuery({ from: 100 })).toBe(
      "SELECT * FROM audit_logs WHERE ts >= 100 ORDER BY ts DESC",
    );
    expect(buildBaseQuery({ to: 200 })).toBe(
      "SELECT * FROM audit_logs WHERE ts <= 200 ORDER BY ts DESC",
    );
    expect(buildBaseQuery({ from: 100, to: 200 })).toBe(
      "SELECT * FROM audit_logs WHERE ts >= 100 AND ts <= 200 ORDER BY ts DESC",
    );
  });
});

describe("toggleSqlCondition", () => {
  it("adds an equality condition, creating WHERE before the ORDER BY tail", () => {
    expect(toggleSqlCondition("SELECT * FROM audit_logs ORDER BY ts DESC", "status", "error")).toBe(
      "SELECT * FROM audit_logs WHERE status = 'error' ORDER BY ts DESC",
    );
  });

  it("removes the condition when toggled again, and preserves a trailing semicolon", () => {
    const once = toggleSqlCondition("SELECT * FROM audit_logs;", "status", "error");
    expect(once).toBe("SELECT * FROM audit_logs WHERE status = 'error';");
    expect(toggleSqlCondition(once, "status", "error")).toBe("SELECT * FROM audit_logs;");
  });

  it("appends alongside existing conditions and leaves other values alone", () => {
    const sql = "SELECT * FROM audit_logs WHERE status = 'ok' ORDER BY ts DESC";
    expect(toggleSqlCondition(sql, "status", "error")).toBe(
      "SELECT * FROM audit_logs WHERE status = 'ok' AND status = 'error' ORDER BY ts DESC",
    );
  });

  it("escapes single quotes in values", () => {
    const sql = toggleSqlCondition("SELECT * FROM audit_logs", "actor_name", "o'brien");
    expect(sql).toBe("SELECT * FROM audit_logs WHERE actor_name = 'o''brien'");
    expect(toggleSqlCondition(sql, "actor_name", "o'brien")).toBe("SELECT * FROM audit_logs");
  });
});

describe("applyTimeBounds", () => {
  it("replaces existing ts bounds without disturbing other conditions", () => {
    const sql = "SELECT * FROM audit_logs WHERE ts >= 10 AND status = 'ok' ORDER BY ts DESC";
    expect(applyTimeBounds(sql, { from: 100, to: 200 })).toBe(
      "SELECT * FROM audit_logs WHERE ts >= 100 AND status = 'ok' AND ts <= 200 ORDER BY ts DESC",
    );
  });

  it("creates WHERE when the query has none, and clears bounds for an empty range", () => {
    expect(applyTimeBounds("SELECT * FROM audit_logs ORDER BY ts DESC", { from: 5 })).toBe(
      "SELECT * FROM audit_logs WHERE ts >= 5 ORDER BY ts DESC",
    );
    expect(applyTimeBounds("SELECT * FROM audit_logs WHERE ts >= 5 AND status = 'ok'", {})).toBe(
      "SELECT * FROM audit_logs WHERE status = 'ok'",
    );
  });
});

describe("stripLimitOffset", () => {
  it("removes LIMIT and OFFSET clauses only", () => {
    expect(stripLimitOffset("SELECT * FROM audit_logs LIMIT 10 OFFSET 20")).toBe(
      "SELECT * FROM audit_logs",
    );
    expect(stripLimitOffset("SELECT * FROM audit_logs ORDER BY ts DESC")).toBe(
      "SELECT * FROM audit_logs ORDER BY ts DESC",
    );
  });
});

describe("normalizeQueryRows", () => {
  it("normalises a full row: ms timestamps to seconds, JSON-string details parsed", () => {
    const [row] = normalizeQueryRows([
      {
        id: "abc",
        ts: 1_800_000_000_123,
        actor_type: "agent",
        actor_id: 9,
        operation: "tool_call",
        status: "error",
        severity: "high",
        details: '{"tool":"search"}',
        mcp_id: "4",
        workspace_id: 2,
        duration_ms: "12.5",
      },
    ]);
    expect(row?.id).toBe("abc");
    expect(row?.ts).toBe(1_800_000_000);
    expect(row?.actor_id).toBe("9");
    expect(row?.details).toEqual({ tool: "search" });
    expect(row?.mcp_id).toBe(4);
    expect(row?.workspace_id).toBe(2);
    expect(row?.duration_ms).toBe(12.5);
  });

  it("fills defaults for a sparse row and synthesises id/summary", () => {
    const [row] = normalizeQueryRows([{ ts: "2026-01-01T00:00:00Z", details: "{not json" }]);
    expect(row?.id).toBe("row-0");
    expect(row?.ts).toBe(Date.parse("2026-01-01T00:00:00Z") / 1000);
    expect(row?.actor_type).toBe("unknown");
    expect(row?.operation).toBe("unknown");
    expect(row?.status).toBe("ok");
    expect(row?.severity).toBe("info");
    expect(row?.details).toBeNull();
    expect(row?.workspace_id).toBeNull();
    expect(row?.summary).toBe("unknown: unknown");
  });

  it("accepts seconds and numeric-string timestamps, and object details as-is", () => {
    const [row] = normalizeQueryRows([{ ts: "1700000000", details: { a: 1 }, summary: "given" }]);
    expect(row?.ts).toBe(1_700_000_000);
    expect(row?.details).toEqual({ a: 1 });
    expect(row?.summary).toBe("given");
  });
});

describe("parseTimeBounds", () => {
  it("extracts ts bounds written by applyTimeBounds", () => {
    const sql = applyTimeBounds("SELECT * FROM audit_logs WHERE status = 'ok'", {
      from: 100,
      to: 200,
    });
    expect(parseTimeBounds(sql)).toEqual({ from: 100, to: 200 });
  });

  it("returns only the bounds present, and {} when there are none", () => {
    expect(parseTimeBounds("SELECT * FROM audit_logs WHERE ts >= 5 ORDER BY ts DESC")).toEqual({
      from: 5,
    });
    expect(parseTimeBounds("SELECT * FROM audit_logs ORDER BY ts DESC")).toEqual({});
  });
});
