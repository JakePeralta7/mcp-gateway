import { describe, expect, it } from "vitest";
import { pageTitleFor } from "./page-title";

describe("pageTitleFor", () => {
  it("returns the fixed titles for known routes", () => {
    expect(pageTitleFor("/")).toBe("Dashboard");
    expect(pageTitleFor("/agents")).toBe("Agents");
    expect(pageTitleFor("/api-access")).toBe("API access");
    expect(pageTitleFor("/mcps/revisions")).toBe("MCPs · Revisions");
    expect(pageTitleFor("/settings")).toBe("Settings");
  });

  it("derives a settings section title from the slug", () => {
    expect(pageTitleFor("/settings/mcp-servers")).toBe("Settings \u00B7 Mcp Servers");
  });

  it("prefers registry labels for settings sections", () => {
    expect(pageTitleFor("/settings/mcp-servers", { "mcp-servers": "MCP servers" })).toBe(
      "Settings \u00B7 MCP servers",
    );
  });

  it("returns undefined for unknown routes", () => {
    expect(pageTitleFor("/no-such-route")).toBeUndefined();
    expect(pageTitleFor("/settings/")).toBeUndefined();
  });
});
