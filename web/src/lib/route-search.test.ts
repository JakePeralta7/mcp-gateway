import { describe, expect, it } from "vitest";
import {
  validateAuditSearch,
  validateConfiguredMcpSearch,
  validatePolicySearch,
  validateRevisionSearch,
} from "./route-search";

describe("validateAuditSearch", () => {
  it("returns the 24h default for absent params", () => {
    expect(validateAuditSearch({})).toEqual({ range: "24h" });
  });

  it("keeps a valid range and decoded q together", () => {
    const q = "SELECT * FROM audit_logs WHERE severity = 'error' ORDER BY ts DESC";
    expect(validateAuditSearch({ range: "7d", q })).toEqual({ range: "7d", q });
  });

  it("keeps an explicitly empty q (cleared editor) distinct from absent", () => {
    expect(validateAuditSearch({ q: "" })).toEqual({ range: "24h", q: "" });
  });

  it("falls back per-param: invalid range -> 24h, valid q survives", () => {
    expect(validateAuditSearch({ range: "bogus", q: "SELECT 1" })).toEqual({
      range: "24h",
      q: "SELECT 1",
    });
  });

  it("drops a non-string q (JSON-parsed number/boolean) but keeps a valid range", () => {
    expect(validateAuditSearch({ range: "1h", q: 123 })).toEqual({ range: "1h" });
    expect(validateAuditSearch({ range: "1h", q: true })).toEqual({ range: "1h" });
    expect(validateAuditSearch({ range: ["7d"] })).toEqual({ range: "24h" });
  });

  it("keeps the category filter alongside the other listUserAudit params", () => {
    expect(validateAuditSearch({ category: "tool", status: "ok" })).toEqual({
      range: "24h",
      category: "tool",
      status: "ok",
    });
    expect(validateAuditSearch({ category: "" }).category).toBeUndefined();
  });

  it("drops unknown params from the validated output", () => {
    expect(validateAuditSearch({ range: "all", bogus: "x" })).toEqual({ range: "all" });
  });

  it("accepts every TIME_RANGES preset including custom", () => {
    for (const value of ["1h", "24h", "7d", "30d", "all", "custom"]) {
      expect(validateAuditSearch({ range: value }).range).toBe(value);
    }
  });
});

describe("validateConfiguredMcpSearch", () => {
  it("returns the old useState defaults for absent params", () => {
    expect(validateConfiguredMcpSearch({})).toEqual({
      health: "all",
      enabled: "all",
      sort: "attention",
    });
  });

  it("keeps valid q/health/enabled/sort together", () => {
    expect(
      validateConfiguredMcpSearch({
        q: "alpha",
        health: "needs_attention",
        enabled: "disabled",
        sort: "last_seen",
      }),
    ).toEqual({ q: "alpha", health: "needs_attention", enabled: "disabled", sort: "last_seen" });
  });

  it("falls back per-param and keeps the valid subset", () => {
    expect(
      validateConfiguredMcpSearch({ q: "beta", health: "nope", enabled: "yes", sort: "random" }),
    ).toEqual({ q: "beta", health: "all", enabled: "all", sort: "attention" });
  });

  it("omits an empty q and drops non-string values", () => {
    expect(validateConfiguredMcpSearch({ q: "", health: 3 })).toEqual({
      health: "all",
      enabled: "all",
      sort: "attention",
    });
  });
});

describe("validatePolicySearch / validateRevisionSearch", () => {
  it("accepts positive integers as numbers and digit strings", () => {
    expect(validatePolicySearch({ policy: 3 })).toEqual({ policy: 3 });
    expect(validatePolicySearch({ policy: "3" })).toEqual({ policy: 3 });
    expect(validateRevisionSearch({ revision: 42 })).toEqual({ revision: 42 });
  });

  it("drops zero, negatives, floats, and non-numeric values", () => {
    for (const bad of [0, -2, 2.5, "abc", "2.5", "", true, null, undefined, [3], {}]) {
      expect(validatePolicySearch({ policy: bad })).toEqual({});
      expect(validateRevisionSearch({ revision: bad })).toEqual({});
    }
  });

  it("returns {} for absent params (no selection)", () => {
    expect(validatePolicySearch({})).toEqual({});
    expect(validateRevisionSearch({})).toEqual({});
  });
});
