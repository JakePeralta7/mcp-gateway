import {
  createRootRoute,
  createRoute,
  createRouter,
  lazyRouteComponent,
  Navigate,
  stripSearchParams,
} from "@tanstack/react-router";
import { ErrorState } from "@ui/ui/ErrorState";
import { AdminLayout } from "./components/layout/admin-layout";
import { ProtectedLayout } from "./components/layout/protected-layout";
import { RootGate } from "./components/layout/root-gate";
import { RouteNotFound, RoutePending } from "./components/layout/route-fallbacks";
import {
  AUDIT_DEFAULT_RANGE,
  validateAuditSearch,
  validateConfiguredMcpSearch,
  validatePolicySearch,
  validateRevisionSearch,
} from "./lib/route-search";
import { AgentsPage } from "./pages/agents/agents-page";
import { CachePage } from "./pages/cache/cache-page";
import { DashboardPage } from "./pages/dashboard/dashboard-page";
import { DocsLayout } from "./pages/docs/docs-layout";
import { GroupsPage } from "./pages/groups/groups-page";
import { LoginPage } from "./pages/login/login-page";
import { McpsLayout } from "./pages/mcps/mcps-layout";
import { PoliciesPage } from "./pages/policies/policies-page";
import { SetupPage } from "./pages/setup/setup-page";
import { UsersPage } from "./pages/users/users-page";
import { WorkspacesPage } from "./pages/workspaces/workspaces-page";

// Heavy pages are lazy-loaded (same pattern as DocsPage below) so their
// dependencies stay out of the initial bundle: Audit pulls in Monaco and
// Recharts, Settings/Skills/MCPs-configured pull in large form trees.
const AuditPage = lazyRouteComponent(() => import("./pages/audit/audit-page"), "AuditPage");
const CatalogPage = lazyRouteComponent(() => import("./pages/mcps/catalog-page"), "CatalogPage");
const CatalogRevisionsPage = lazyRouteComponent(
  () => import("./pages/mcps/catalog-revisions-page"),
  "CatalogRevisionsPage",
);
const ConfiguredPage = lazyRouteComponent(
  () => import("./pages/mcps/configured-page"),
  "ConfiguredPage",
);
const SkillsPage = lazyRouteComponent(() => import("./pages/skills/skills-page"), "SkillsPage");
const SkillSourcesPage = lazyRouteComponent(
  () => import("./pages/skills/skill-sources-page"),
  "SkillSourcesPage",
);
const SettingsLayout = lazyRouteComponent(
  () => import("./pages/settings/settings-page"),
  "SettingsLayout",
);
const SettingsIndexRoute = lazyRouteComponent(
  () => import("./pages/settings/settings-page"),
  "SettingsIndexRoute",
);
const SettingsPage = lazyRouteComponent(
  () => import("./pages/settings/settings-page"),
  "SettingsPage",
);
const TrustedCAsPage = lazyRouteComponent(
  () => import("./pages/settings/trusted-cas-page"),
  "TrustedCAsPage",
);
const ApiAccessPage = lazyRouteComponent(
  () => import("./pages/settings/api-access-page"),
  "ApiAccessPage",
);

/** Router-wide fallback for route render/loader errors; `reset` retries the route. */
function RouteErrorComponent({ error, reset }: { error: unknown; reset: () => void }) {
  return (
    <div className="flex min-h-75 items-center justify-center p-8">
      <ErrorState
        error={error}
        title="Couldn't load this page"
        onRetry={reset}
        formatError={(err) => ({
          message: "This page could not finish loading. Try again.",
          detail: err instanceof Error ? err.message : undefined,
        })}
      />
    </div>
  );
}

const rootRoute = createRootRoute({
  component: RootGate,
});

const setupRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/setup",
  component: SetupPage,
});

const loginRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/login",
  component: LoginPage,
});

const protectedLayoutRoute = createRoute({
  getParentRoute: () => rootRoute,
  id: "protected",
  component: ProtectedLayout,
});

const indexRoute = createRoute({
  getParentRoute: () => protectedLayoutRoute,
  path: "/",
  component: DashboardPage,
});

const mcpsLayoutRoute = createRoute({
  getParentRoute: () => protectedLayoutRoute,
  path: "/mcps",
  component: McpsLayout,
});

const mcpsIndexRoute = createRoute({
  getParentRoute: () => mcpsLayoutRoute,
  path: "/",
  component: () => <Navigate to="/mcps/configured" />,
});

const mcpsCatalogRoute = createRoute({
  getParentRoute: () => mcpsLayoutRoute,
  path: "/catalog",
  component: CatalogPage,
});

const mcpsConfiguredRoute = createRoute({
  getParentRoute: () => mcpsLayoutRoute,
  path: "/configured",
  component: ConfiguredPage,
  validateSearch: validateConfiguredMcpSearch,
  // Keep default views' URLs clean when navigated to without search params.
  search: {
    middlewares: [stripSearchParams({ health: "all", enabled: "all", sort: "attention" })],
  },
});

const agentsRoute = createRoute({
  getParentRoute: () => protectedLayoutRoute,
  path: "/agents",
  component: AgentsPage,
});

const policiesRoute = createRoute({
  getParentRoute: () => protectedLayoutRoute,
  path: "/policies",
  component: PoliciesPage,
  validateSearch: validatePolicySearch,
});

const auditRoute = createRoute({
  getParentRoute: () => protectedLayoutRoute,
  path: "/audit",
  component: AuditPage,
  validateSearch: validateAuditSearch,
  search: { middlewares: [stripSearchParams({ range: AUDIT_DEFAULT_RANGE })] },
});

const cacheRoute = createRoute({
  getParentRoute: () => protectedLayoutRoute,
  path: "/cache",
  component: CachePage,
});

const workspacesRoute = createRoute({
  getParentRoute: () => protectedLayoutRoute,
  path: "/workspaces",
  component: WorkspacesPage,
});

// Personal token management: available to admin and user sessions alike.
const apiAccessRoute = createRoute({
  getParentRoute: () => protectedLayoutRoute,
  path: "/api-access",
  component: ApiAccessPage,
});

// Superadmin-only pages share a pathless guard under the protected layout.
const adminLayoutRoute = createRoute({
  getParentRoute: () => protectedLayoutRoute,
  id: "admin",
  component: AdminLayout,
});

const skillsRoute = createRoute({
  getParentRoute: () => adminLayoutRoute,
  path: "/skills",
  component: SkillsPage,
});

const skillSourcesRoute = createRoute({
  getParentRoute: () => adminLayoutRoute,
  path: "/skills/sources",
  component: SkillSourcesPage,
});

const catalogRevisionsRoute = createRoute({
  getParentRoute: () => adminLayoutRoute,
  path: "/mcps/revisions",
  component: CatalogRevisionsPage,
  validateSearch: validateRevisionSearch,
});

const usersRoute = createRoute({
  getParentRoute: () => adminLayoutRoute,
  path: "/users",
  component: UsersPage,
});

const groupsRoute = createRoute({
  getParentRoute: () => adminLayoutRoute,
  path: "/groups",
  component: GroupsPage,
});

const settingsLayoutRoute = createRoute({
  getParentRoute: () => adminLayoutRoute,
  path: "/settings",
  component: SettingsLayout,
});

const settingsIndexRoute = createRoute({
  getParentRoute: () => settingsLayoutRoute,
  path: "/",
  component: SettingsIndexRoute,
});

const settingsCARoute = createRoute({
  getParentRoute: () => settingsLayoutRoute,
  path: "trusted-cas",
  component: TrustedCAsPage,
});

const settingsSectionRoute = createRoute({
  getParentRoute: () => settingsLayoutRoute,
  path: "$section",
  component: SettingsPage,
});

// Docs are lazy-loaded so the Markdown renderer and page content stay out of
// the initial bundle; the route is public but swaps to the app shell when
// the visitor has a session.
const DocsPage = lazyRouteComponent(() => import("./pages/docs/docs-page"), "DocsPageRoute");

const docsLayoutRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/docs",
  component: DocsLayout,
});

const docsIndexRoute = createRoute({
  getParentRoute: () => docsLayoutRoute,
  path: "/",
  component: DocsPage,
});

const docsPageRoute = createRoute({
  getParentRoute: () => docsLayoutRoute,
  path: "$",
  component: DocsPage,
});

const routeTree = rootRoute.addChildren([
  setupRoute,
  loginRoute,
  docsLayoutRoute.addChildren([docsIndexRoute, docsPageRoute]),
  protectedLayoutRoute.addChildren([
    indexRoute,
    mcpsLayoutRoute.addChildren([mcpsIndexRoute, mcpsCatalogRoute, mcpsConfiguredRoute]),
    agentsRoute,
    policiesRoute,
    auditRoute,
    cacheRoute,
    workspacesRoute,
    apiAccessRoute,
    adminLayoutRoute.addChildren([
      skillsRoute,
      skillSourcesRoute,
      catalogRevisionsRoute,
      usersRoute,
      groupsRoute,
      settingsLayoutRoute.addChildren([settingsIndexRoute, settingsCARoute, settingsSectionRoute]),
    ]),
  ]),
]);

export const router = createRouter({
  routeTree,
  defaultPreload: false,
  defaultStaleTime: 0,
  // Router-level defaults (the API location in current TanStack Router): any
  // route without its own component renders these in place, keeping the
  // surrounding layout mounted.
  defaultErrorComponent: RouteErrorComponent,
  defaultPendingComponent: RoutePending,
  defaultNotFoundComponent: RouteNotFound,
});

declare module "@tanstack/react-router" {
  interface Register {
    router: typeof router;
  }
}
