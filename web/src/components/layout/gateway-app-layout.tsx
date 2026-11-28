import { useLocation, useNavigate } from "@tanstack/react-router";
import { AppLayout, LoadingSpinner, type NavFooterLink, type NavItem } from "@ui";
import {
  BookOpen,
  LayoutDashboard,
  Moon,
  Settings,
  Sun,
  UserRound,
  Users,
} from "lucide-react";
import { useCallback, type ReactNode } from "react";
import { useConfig, useLogout, useMe } from "../../api/hooks";
import { WorkspaceProvider } from "../../contexts/workspace-context";
import {
  REPOSITORY_ICON_DARK_URL,
  REPOSITORY_ICON_URL,
  type UiIconName,
} from "../../lib/icons";
import { formatSectionLabel, settingsSectionPath } from "../../lib/settings-sections";
import { useIsDark, useTheme } from "../../lib/theme";
import { formatApiError } from "../../lib/utils";
import { isWorkspaceScopedPath } from "../../lib/workspace-routes";
import { Icon } from "../ui/icon";
import { ToastViewport, useToast } from "../ui/toast";
import { WorkspaceSelector } from "./workspace-selector";

function uiIcon(name: UiIconName) {
  function UiIcon({ className, size = 16 }: { className?: string; size?: number }) {
    return <Icon name={name} size={size} className={className} />;
  }
  return UiIcon;
}

const NAV_ITEMS: NavItem[] = [
  { path: "/", label: "Dashboard", icon: LayoutDashboard },
  {
    path: "/mcps",
    label: "MCPs",
    icon: uiIcon("server"),
    sub: [
      { path: "/mcps/catalog", label: "Catalog" },
      { path: "/mcps/configured", label: "Configured" },
    ],
  },
  { path: "/agents", label: "Agents", icon: uiIcon("agent") },
  { path: "/policies", label: "Policies", icon: uiIcon("policy") },
  { path: "/workspaces", label: "Workspaces", icon: uiIcon("workspace") },
  { path: "/audit", label: "Audit", icon: uiIcon("audit") },
  { path: "/cache", label: "Cache", icon: uiIcon("cache") },
  { path: "/docs", label: "Docs", icon: BookOpen },
];

const ADMIN_NAV_ITEMS: NavItem[] = [
  { path: "/users", label: "Users", icon: UserRound },
  { path: "/groups", label: "Groups", icon: Users },
];

function RepositoryIcon() {
  const dark = useIsDark();
  return (
    <img
      src={dark ? REPOSITORY_ICON_DARK_URL : REPOSITORY_ICON_URL}
      alt="GitHub"
      width={16}
      height={16}
      className="shrink-0"
    />
  );
}

const FOOTER_LINKS: NavFooterLink[] = [
  {
    href: "https://github.com/JakePeralta7/mcp-gateway",
    label: "GitHub",
    title: "View on GitHub",
    icon: <RepositoryIcon />,
  },
];

function useSignOut() {
  const navigate = useNavigate();
  const { toast } = useToast();
  const logout = useLogout();

  return useCallback(async () => {
    try {
      await logout.mutateAsync();
      navigate({ to: "/login" });
      toast("success", "Signed out");
    } catch (err) {
      const { message } = formatApiError(err);
      toast("error", "Could not sign out", message);
    }
  }, [logout, navigate, toast]);
}

/** Workspace switcher and theme toggle; the shared Nav owns user/sign-out. */
function Header() {
  const location = useLocation();
  const { toggleTheme } = useTheme();
  const dark = useIsDark();

  return (
    <header className="flex h-14 shrink-0 items-center justify-between border-b border-border-default bg-bg-surface px-4 lg:px-6">
      <div className="flex min-w-0 items-center gap-2">
        {isWorkspaceScopedPath(location.pathname) ? <WorkspaceSelector /> : null}
      </div>
      <div className="flex items-center gap-2">
        <button
          onClick={toggleTheme}
          className="focus-ring flex h-8 w-8 items-center justify-center rounded-md text-fg-muted hover:bg-bg-muted hover:text-fg"
          title={dark ? "Switch to light theme" : "Switch to dark theme"}
          aria-label={dark ? "Switch to light theme" : "Switch to dark theme"}
        >
          {dark ? <Sun className="h-4 w-4" /> : <Moon className="h-4 w-4" />}
        </button>
      </div>
    </header>
  );
}

/** Gateway-specific composition of the shared, router-agnostic AppLayout. */
export function GatewayAppLayout({ children }: { children: ReactNode }) {
  const me = useMe();
  const config = useConfig({ enabled: me.data?.role === "admin" });
  const signOut = useSignOut();

  if (me.isLoading) return <LoadingSpinner fullPage />;

  if (!me.data) return <>{children}</>;

  const user = me.data;
  const settingsItem: NavItem = {
    path: "/settings",
    label: "Settings",
    icon: Settings,
    sub: [
      ...(config.data?.sections ?? []).map((section) => ({
        path: settingsSectionPath(section),
        label: formatSectionLabel(section),
      })),
      { path: "/settings/trusted-cas", label: "Trusted CAs" },
    ],
  };
  const items =
    user.role === "admin"
      ? [...NAV_ITEMS, ...ADMIN_NAV_ITEMS, settingsItem]
      : NAV_ITEMS;

  return (
    <WorkspaceProvider>
      <AppLayout
        items={items}
        brand={<Icon name="logo-mark" category="brand" size={20} />}
        title="mcp-gateway"
        user={user.display_name ?? user.username}
        onLogout={() => void signOut()}
        storageKey="mcp-gateway:sidebar-collapsed"
        footerLinks={FOOTER_LINKS}
        header={<Header />}
        toaster={<ToastViewport />}
      >
        {children}
      </AppLayout>
    </WorkspaceProvider>
  );
}
