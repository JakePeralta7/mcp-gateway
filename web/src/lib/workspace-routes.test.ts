import { describe, expect, it } from "vitest";
import { isWorkspaceScopedPath } from "./workspace-routes";

describe("isWorkspaceScopedPath", () => {
  it("treats the dashboard root as workspace-scoped, exact match only", () => {
    expect(isWorkspaceScopedPath("/")).toBe(true);
    expect(isWorkspaceScopedPath("")).toBe(false);
  });

  it("matches a scoped route and its children", () => {
    expect(isWorkspaceScopedPath("/mcps")).toBe(true);
    expect(isWorkspaceScopedPath("/mcps/catalog")).toBe(true);
    expect(isWorkspaceScopedPath("/mcps/configured")).toBe(true);
    expect(isWorkspaceScopedPath("/agents")).toBe(true);
    expect(isWorkspaceScopedPath("/policies")).toBe(true);
    expect(isWorkspaceScopedPath("/cache")).toBe(true);
    expect(isWorkspaceScopedPath("/skills")).toBe(true);
    expect(isWorkspaceScopedPath("/skills/sources")).toBe(true);
  });

  it("inherits workspaceScoped from the parent chain", () => {
    // Declared only on mcpsLayoutRoute; the index/catalog/configured children inherit it.
    expect(isWorkspaceScopedPath("/mcps/catalog/extra")).toBe(true);
    expect(isWorkspaceScopedPath("/skills/sources/extra")).toBe(true);
  });

  it("chooses the longest matching route so global descendants stay global", () => {
    // /mcps is scoped, but /mcps/revisions belongs to the global admin layout.
    expect(isWorkspaceScopedPath("/mcps/revisions")).toBe(false);
    expect(isWorkspaceScopedPath("/audit")).toBe(false);
    expect(isWorkspaceScopedPath("/settings")).toBe(false);
    expect(isWorkspaceScopedPath("/settings/mcp-servers")).toBe(false);
    expect(isWorkspaceScopedPath("/workspaces")).toBe(false);
    expect(isWorkspaceScopedPath("/users")).toBe(false);
    expect(isWorkspaceScopedPath("/docs")).toBe(false);
    expect(isWorkspaceScopedPath("/docs/operations/observability")).toBe(false);
    expect(isWorkspaceScopedPath("/login")).toBe(false);
  });

  it("requires a path-segment boundary, not a bare string prefix", () => {
    expect(isWorkspaceScopedPath("/mcpsx")).toBe(false);
    expect(isWorkspaceScopedPath("/agents2")).toBe(false);
    expect(isWorkspaceScopedPath("/policies-old")).toBe(false);
  });

  it("ignores query strings, hashes and trailing slashes", () => {
    expect(isWorkspaceScopedPath("/mcps/catalog?q=x")).toBe(true);
    expect(isWorkspaceScopedPath("/mcps/revisions?revision=3")).toBe(false);
    expect(isWorkspaceScopedPath("/agents/")).toBe(true);
  });
});
