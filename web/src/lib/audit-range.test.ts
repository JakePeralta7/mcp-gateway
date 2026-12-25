import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import {
  applyTimeBounds,
  buildBaseQuery,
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

const read = (file: string) => readFileSync(new URL(file, import.meta.url), "utf8");

describe("generated audit query types", () => {
  it("query rows are not re-normalized on the client", () => {
    expect(read("./audit-range.ts")).not.toMatch(/normalizeQueryRows|toEpochSeconds/);
    expect(read("../pages/audit/audit-page.tsx")).not.toMatch(/normalizeQueryRows/);
  });

  it("audit query types are generated from the OpenAPI schema", () => {
    const types = read("../api/types.ts");
    expect(types).toMatch(/export type AuditQueryResponse = Schemas\["AuditQueryResultOut"\]/);
    expect(types).toMatch(/export type AuditColumnsResponse = Schemas\["AuditColumnsOut"\]/);
    expect(types).not.toMatch(/export interface AuditQueryResponse/);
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
