import { describe, expect, it } from "vitest";
import { isWorkspaceScopedPath } from "./workspace-routes";

describe("isWorkspaceScopedPath", () => {
  it("treats the dashboard root as workspace-scoped, exact match only", () => {
    expect(isWorkspaceScopedPath("/")).toBe(true);
    expect(isWorkspaceScopedPath("")).toBe(false);
  });

  it("matches a scoped prefix and its children", () => {
    expect(isWorkspaceScopedPath("/mcps")).toBe(true);
    expect(isWorkspaceScopedPath("/mcps/catalog")).toBe(true);
    expect(isWorkspaceScopedPath("/mcps/configured")).toBe(true);
    expect(isWorkspaceScopedPath("/agents")).toBe(true);
    expect(isWorkspaceScopedPath("/policies")).toBe(true);
    expect(isWorkspaceScopedPath("/cache")).toBe(true);
    expect(isWorkspaceScopedPath("/skills")).toBe(true);
    expect(isWorkspaceScopedPath("/skills/sources")).toBe(true);
  });

  it("requires a path-segment boundary, not a bare string prefix", () => {
    expect(isWorkspaceScopedPath("/mcpsx")).toBe(false);
    expect(isWorkspaceScopedPath("/agents2")).toBe(false);
    expect(isWorkspaceScopedPath("/policies-old")).toBe(false);
  });

  it("treats global pages as not workspace-scoped", () => {
    expect(isWorkspaceScopedPath("/audit")).toBe(false);
    expect(isWorkspaceScopedPath("/workspaces")).toBe(false);
    expect(isWorkspaceScopedPath("/users")).toBe(false);
    expect(isWorkspaceScopedPath("/settings")).toBe(false);
    expect(isWorkspaceScopedPath("/settings/mcp-servers")).toBe(false);
    expect(isWorkspaceScopedPath("/docs")).toBe(false);
    expect(isWorkspaceScopedPath("/login")).toBe(false);
  });
});
