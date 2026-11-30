import {
  createRootRoute,
  createRoute,
  createRouter,
  lazyRouteComponent,
  Navigate,
} from "@tanstack/react-router";
import { RootGate } from "./components/layout/root-gate";
import { ProtectedLayout } from "./components/layout/protected-layout";
import { AdminLayout } from "./components/layout/admin-layout";
import { SetupPage } from "./pages/setup/setup-page";
import { LoginPage } from "./pages/login/login-page";
import { DashboardPage } from "./pages/dashboard/dashboard-page";
import { ConfiguredPage } from "./pages/mcps/configured-page";
import { CatalogPage } from "./pages/mcps/catalog-page";
import { McpsLayout } from "./pages/mcps/mcps-layout";
import { AgentsPage } from "./pages/agents/agents-page";
import { PoliciesPage } from "./pages/policies/policies-page";
import { AuditPage } from "./pages/audit/audit-page";
import { CachePage } from "./pages/cache/cache-page";
import { WorkspacesPage } from "./pages/workspaces/workspaces-page";
import { UsersPage } from "./pages/users/users-page";
import { GroupsPage } from "./pages/groups/groups-page";
import { SkillsPage } from "./pages/skills/skills-page";
import {
  SettingsIndexRoute,
  SettingsLayout,
  SettingsPage,
} from "./pages/settings/settings-page";
import { TrustedCAsPage } from "./pages/settings/trusted-cas-page";
import { DocsLayout } from "./pages/docs/docs-layout";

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
});

const auditRoute = createRoute({
  getParentRoute: () => protectedLayoutRoute,
  path: "/audit",
  component: AuditPage,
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
const DocsPage = lazyRouteComponent(
  () => import("./pages/docs/docs-page"),
  "DocsPageRoute",
);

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
    mcpsLayoutRoute.addChildren([
      mcpsIndexRoute,
      mcpsCatalogRoute,
      mcpsConfiguredRoute,
    ]),
    agentsRoute,
    policiesRoute,
    auditRoute,
    cacheRoute,
    workspacesRoute,
    adminLayoutRoute.addChildren([
      skillsRoute,
      usersRoute,
      groupsRoute,
      settingsLayoutRoute.addChildren([
        settingsIndexRoute,
        settingsCARoute,
        settingsSectionRoute,
      ]),
    ]),
  ]),
]);

export const router = createRouter({
  routeTree,
  defaultPreload: false,
  defaultStaleTime: 0,
});

declare module "@tanstack/react-router" {
  interface Register {
    router: typeof router;
  }
}
