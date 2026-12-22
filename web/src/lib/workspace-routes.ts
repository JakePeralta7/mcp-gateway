import { ROUTE_MANIFEST, type RouteSpec } from "./routes";

interface ResolvedRoute {
  name: string;
  /** Full URL pattern, e.g. "/mcps", "/settings/$section", "/docs/$". */
  segments: string[];
  /** Manifest nesting depth; breaks ties between a layout and its index route. */
  depth: number;
  /** Own flag or inherited from any ancestor route. */
  workspaceScoped: boolean;
}

function joinPath(parent: string, child: string | undefined): string {
  if (!child || child === "/") return parent;
  const base = parent === "/" ? "" : parent.replace(/\/+$/, "");
  const segment = child.replace(/^\/+/, "").replace(/\/+$/, "");
  return `${base}/${segment}` || "/";
}

function buildResolvedRoutes(): ResolvedRoute[] {
  const byName = new Map(ROUTE_MANIFEST.map((route) => [route.name, route] as const));

  const fullPaths = new Map<string, string>();
  const resolvePath = (route: RouteSpec, seen: Set<string> = new Set()): string => {
    const cached = fullPaths.get(route.name);
    if (cached !== undefined) return cached;
    if (seen.has(route.name)) return "/";
    seen.add(route.name);
    const parent = route.parent ? byName.get(route.parent) : undefined;
    const parentPath = parent ? resolvePath(parent, seen) : "/";
    const path = joinPath(parentPath, route.path);
    fullPaths.set(route.name, path);
    return path;
  };

  const scoped = new Map<string, boolean>();
  const resolveScoped = (route: RouteSpec, seen: Set<string> = new Set()): boolean => {
    const cached = scoped.get(route.name);
    if (cached !== undefined) return cached;
    if (seen.has(route.name)) return false;
    seen.add(route.name);
    const parent = route.parent ? byName.get(route.parent) : undefined;
    const value = route.workspaceScoped === true || (parent ? resolveScoped(parent, seen) : false);
    scoped.set(route.name, value);
    return value;
  };

  const depth = (route: RouteSpec, seen: Set<string> = new Set()): number => {
    if (!route.parent || seen.has(route.name)) return 0;
    seen.add(route.name);
    const parent = byName.get(route.parent);
    return parent ? depth(parent, seen) + 1 : 1;
  };

  return ROUTE_MANIFEST.map((route) => ({
    name: route.name,
    segments: resolvePath(route).split("/").filter(Boolean),
    depth: depth(route),
    workspaceScoped: resolveScoped(route),
  }));
}

const RESOLVED_ROUTES = buildResolvedRoutes().sort(
  (a, b) =>
    b.segments.length - a.segments.length ||
    b.depth - a.depth ||
    b.segments.join("/").length - a.segments.join("/").length,
);

function matches(pattern: string[], path: string[]): boolean {
  if (pattern.length === 0) return path.length === 0;
  for (let index = 0; index < pattern.length; index += 1) {
    const segment = pattern[index];
    // "$" is a splat: it matches the rest of the path. "$name" matches one segment.
    if (segment === "$") return true;
    if (index >= path.length) return false;
    if (segment.startsWith("$")) continue;
    if (segment !== path[index]) return false;
  }
  // Prefix match: layout routes cover their descendants. The longest matching
  // route is chosen first, so a more specific child always wins.
  return true;
}

function pathSegments(pathname: string): string[] {
  const path = pathname.split(/[?#]/, 1)[0].replace(/\/+$/, "");
  return path.split("/").filter(Boolean);
}

/**
 * Whether the current route is scoped to a single workspace. Resolves the
 * route manifest tree instead of flat prefix matching: the longest matching
 * route wins, and `workspaceScoped` is inherited from its parents. This keeps
 * global children of a scoped layout (for example /mcps/revisions under the
 * global admin layout) unscoped while /mcps/catalog stays scoped.
 */
export function isWorkspaceScopedPath(pathname: string): boolean {
  if (!pathname.startsWith("/")) return false;
  const path = pathSegments(pathname);
  const match = RESOLVED_ROUTES.find((route) => matches(route.segments, path));
  return match?.workspaceScoped ?? false;
}
