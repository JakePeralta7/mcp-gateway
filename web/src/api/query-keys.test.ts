import { describe, expect, it } from "vitest";
import { QUERY_KEYS } from "./query-keys";

describe("QUERY_KEYS.mcpTools", () => {
  it("separates cache entries by page size", () => {
    const fifty = QUERY_KEYS.mcpTools(7, false, "", 50);
    const hundred = QUERY_KEYS.mcpTools(7, false, "", 100);
    expect(hundred).not.toEqual(fifty);
    expect(QUERY_KEYS.mcpTools(7, false, "", 50)).toEqual(fifty);
    expect(QUERY_KEYS.mcpTools(7, true, "tool", 1)).not.toEqual(
      QUERY_KEYS.mcpTools(7, false, "tool", 1),
    );
  });
});
