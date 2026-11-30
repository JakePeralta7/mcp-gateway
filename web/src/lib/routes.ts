import manifest from "./routes.json";
import type { UiIconName } from "./icons";

export interface RouteSpec {
  /** Variable name used for the route in `src/router.tsx`. */
  name: string;
  /** Literal path or pathless id declared by the route. */
  path?: string;
  id?: string;
  /** Variable name of the parent route in `src/router.tsx`. */
  parent?: string;
  workspaceScoped?: boolean;
}

export const ROUTE_MANIFEST: RouteSpec[] = manifest.routes as RouteSpec[];

export type NavIcon = UiIconName | "dashboard" | "settings" | "user" | "users" | "docs";

export interface NavDef {
  path: string;
  label: string;
  icon?: NavIcon;
  route: string;
  adminOnly?: boolean;
  dynamic?: "settings-sections";
  children?: NavDef[];
}

/**
 * Primary declaration for sidebar navigation and workspace scope. The TanStack
 * tree in `src/router.tsx` keeps literal typed paths; `check:routes` proves the
 * two stay in sync.
 */
export const NAV_DEFS: NavDef[] = manifest.nav as NavDef[];

/** Workspace prefixes derived from the route manifest, not a second list. */
export const WORKSPACE_SCOPED_PATHS: string[] = ROUTE_MANIFEST.filter(
  (route) => route.workspaceScoped && route.path,
)
  .map((route) => route.path as string)
  .sort((a, b) => b.length - a.length);

/** Filter admin-only branches while preserving manifest order. */
export function visibleNavDefs(isAdmin: boolean): NavDef[] {
  const visible = (def: NavDef): NavDef | null => {
    if (def.adminOnly && !isAdmin) return null;
    const children = def.children?.map(visible).filter((child): child is NavDef => child !== null);
    return children && children.length !== (def.children?.length ?? 0)
      ? { ...def, children }
      : def;
  };
  return NAV_DEFS.map(visible).filter((def): def is NavDef => def !== null);
}
