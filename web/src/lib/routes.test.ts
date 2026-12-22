import { describe, expect, it } from "vitest";
import { NAV_DEFS, ROUTE_MANIFEST, visibleNavDefs } from "./routes";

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

describe("route manifest workspace declarations", () => {
  const byName = new Map(ROUTE_MANIFEST.map((route) => [route.name, route] as const));

  it("marks workspace-context pages as scoped", () => {
    for (const name of [
      "indexRoute",
      "mcpsLayoutRoute",
      "agentsRoute",
      "policiesRoute",
      "cacheRoute",
      "skillsRoute",
      "skillSourcesRoute",
    ]) {
      expect(byName.get(name)?.workspaceScoped, name).toBe(true);
    }
  });

  it("keeps global pages unscoped, including global children of scoped paths", () => {
    for (const name of ["auditRoute", "workspacesRoute", "usersRoute", "settingsLayoutRoute"]) {
      expect(byName.get(name)?.workspaceScoped, name).toBeUndefined();
    }
    // /mcps is scoped, but revisions live under the global admin layout.
    expect(byName.get("catalogRevisionsRoute")?.parent).toBe("adminLayoutRoute");
    expect(byName.get("catalogRevisionsRoute")?.workspaceScoped).toBeUndefined();
  });
});
