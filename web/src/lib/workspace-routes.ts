const WORKSPACE_SCOPED_PATHS = ["/", "/mcps", "/agents", "/policies", "/cache"] as const;

/**
 * Whether the current route is scoped to a single workspace. The workspace
 * selector is only meaningful on these pages; everything else (audit,
 * workspaces, settings, docs) is global.
 */
export function isWorkspaceScopedPath(pathname: string): boolean {
  return WORKSPACE_SCOPED_PATHS.some((path) =>
    path === "/" ? pathname === "/" : pathname === path || pathname.startsWith(`${path}/`),
  );
}
