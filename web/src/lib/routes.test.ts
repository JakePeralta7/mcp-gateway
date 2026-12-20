import { describe, expect, it } from "vitest";
import { NAV_DEFS, visibleNavDefs, WORKSPACE_SCOPED_PATHS } from "./routes";

describe("visibleNavDefs", () => {
  it("shows every entry, in manifest order, to admins", () => {
    const labels = visibleNavDefs(true).map((def) => def.label);
    expect(labels).toEqual(NAV_DEFS.map((def) => def.label));
    expect(labels).toContain("Skills");
    expect(labels).toContain("Settings");
  });

  it("prunes admin-only top-level entries for non-admins", () => {
    const labels = visibleNavDefs(false).map((def) => def.label);
    expect(labels).not.toContain("Skills");
    expect(labels).not.toContain("Settings");
    expect(labels).toContain("Dashboard");
    expect(labels).toContain("MCPs");
    expect(labels).toContain("Access");
  });

  it("prunes admin-only children but keeps the parent when siblings remain", () => {
    const accessForUser = visibleNavDefs(false).find((def) => def.label === "Access");
    expect(accessForUser?.children?.map((child) => child.label)).toEqual([
      "Workspaces",
      "Policies",
    ]);

    const accessForAdmin = visibleNavDefs(true).find((def) => def.label === "Access");
    expect(accessForAdmin?.children?.map((child) => child.label)).toEqual([
      "Workspaces",
      "Users",
      "Groups",
      "Policies",
    ]);
  });

  it("keeps git sources under the admin-only Skills entry", () => {
    const skillsForAdmin = visibleNavDefs(true).find((def) => def.label === "Skills");
    expect(skillsForAdmin?.children?.map((child) => child.label)).toEqual([
      "Catalog",
      "Git sources",
    ]);
    expect(visibleNavDefs(false).find((def) => def.label === "Skills")).toBeUndefined();
  });

  it("does not mutate the manifest when filtering", () => {
    visibleNavDefs(false);
    expect(NAV_DEFS.map((def) => def.label)).toContain("Skills");
    const access = NAV_DEFS.find((def) => def.label === "Access");
    expect(access?.children?.map((child) => child.label)).toEqual([
      "Workspaces",
      "Users",
      "Groups",
      "Policies",
    ]);
  });
});

describe("WORKSPACE_SCOPED_PATHS", () => {
  it("is derived from the workspaceScoped routes in the manifest", () => {
    expect(WORKSPACE_SCOPED_PATHS).toContain("/");
    expect(WORKSPACE_SCOPED_PATHS).toContain("/mcps");
    expect(WORKSPACE_SCOPED_PATHS).toContain("/agents");
    expect(WORKSPACE_SCOPED_PATHS).toContain("/policies");
    expect(WORKSPACE_SCOPED_PATHS).toContain("/cache");
    expect(WORKSPACE_SCOPED_PATHS).toContain("/skills");
    expect(WORKSPACE_SCOPED_PATHS).not.toContain("/audit");
    expect(WORKSPACE_SCOPED_PATHS).not.toContain("/users");
    expect(WORKSPACE_SCOPED_PATHS).not.toContain("/settings");
  });

  it("is sorted by descending path length so longer prefixes win", () => {
    const lengths = WORKSPACE_SCOPED_PATHS.map((path) => path.length);
    expect(lengths).toEqual([...lengths].sort((a, b) => b - a));
  });
});
