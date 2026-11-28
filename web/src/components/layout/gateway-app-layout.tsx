import * as DropdownMenu from "@radix-ui/react-dropdown-menu";
import { useLocation, useNavigate } from "@tanstack/react-router";
import { AppLayout, Spinner, type NavItem } from "@ui";
import {
  BookOpen,
  ChevronDown,
  LayoutDashboard,
  LogOut,
  Moon,
  Settings,
  Sun,
  User as UserIcon,
  UserRound,
  Users,
  Zap,
} from "lucide-react";
import { useCallback, type ReactNode } from "react";
import { useConfig, useLogout, useMe } from "../../api/hooks";
import type { SessionUserOut } from "../../api/types";
import { WorkspaceProvider } from "../../contexts/workspace-context";
import type { UiIconName } from "../../lib/icons";
import { formatSectionLabel, settingsSectionPath } from "../../lib/settings-sections";
import { useIsDark, useTheme } from "../../lib/theme";
import { formatApiError } from "../../lib/utils";
import { isWorkspaceScopedPath } from "../../lib/workspace-routes";
import { Icon } from "../ui/icon";
import { useToast } from "../ui/toast";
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

function Header({ user }: { user: SessionUserOut }) {
  const location = useLocation();
  const { setPreference } = useTheme();
  const dark = useIsDark();
  const signOut = useSignOut();

  return (
    <>
      <a
        href="#main-content"
        className="sr-only focus:not-sr-only focus:fixed focus:left-4 focus:top-4 focus:z-[100] focus:rounded-md focus:bg-bg-surface focus:px-4 focus:py-2 focus:text-sm focus:font-medium focus:text-fg focus:shadow-lg focus:ring-2 focus:ring-border-focus"
      >
        Skip to content
      </a>
      <header className="flex h-14 shrink-0 items-center justify-between border-b border-border-default bg-bg-surface px-4 lg:px-6">
        <div className="flex min-w-0 items-center gap-2">
          {isWorkspaceScopedPath(location.pathname) ? <WorkspaceSelector /> : null}
        </div>
        <div className="flex items-center gap-2">
          <button
            onClick={() => setPreference(dark ? "light" : "dark")}
            className="focus-ring flex h-8 w-8 items-center justify-center rounded-md text-fg-muted hover:bg-bg-muted hover:text-fg"
            title={dark ? "Switch to light theme" : "Switch to dark theme"}
            aria-label={dark ? "Switch to light theme" : "Switch to dark theme"}
          >
            {dark ? <Sun className="h-4 w-4" /> : <Moon className="h-4 w-4" />}
          </button>

          <DropdownMenu.Root>
            <DropdownMenu.Trigger asChild>
              <button className="focus-ring flex items-center gap-2 rounded-md px-2 py-1.5 text-sm text-fg hover:bg-bg-muted">
                <span className="flex h-7 w-7 items-center justify-center rounded-full bg-accent-100 text-accent-700">
                  <UserIcon className="h-4 w-4" />
                </span>
                <span className="max-w-[160px] truncate font-medium">
                  {user.display_name ?? user.username}
                </span>
                <ChevronDown className="h-3.5 w-3.5 text-fg-subtle" />
              </button>
            </DropdownMenu.Trigger>
            <DropdownMenu.Portal>
              <DropdownMenu.Content
                align="end"
                sideOffset={6}
                className="z-50 min-w-[180px] rounded-lg border border-border-default bg-bg-surface p-1 shadow-lg"
              >
                <DropdownMenu.Item
                  onSelect={() => void signOut()}
                  className="focus-ring flex cursor-pointer items-center gap-2 rounded-md px-2.5 py-2 text-sm text-fg outline-none data-[highlighted]:bg-bg-muted"
                >
                  <LogOut className="h-4 w-4 text-fg-muted" />
                  Sign out
                </DropdownMenu.Item>
              </DropdownMenu.Content>
            </DropdownMenu.Portal>
          </DropdownMenu.Root>
        </div>
      </header>
    </>
  );
}

/** Gateway-specific composition of the shared, router-agnostic AppLayout. */
export function GatewayAppLayout({ children }: { children: ReactNode }) {
  const me = useMe();
  const config = useConfig({ enabled: me.data?.role === "admin" });
  const signOut = useSignOut();

  if (me.isLoading) {
    return (
      <div className="flex h-screen items-center justify-center">
        <Spinner />
      </div>
    );
  }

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
        brand={<Zap className="h-4 w-4" />}
        title="mcp-gateway"
        user={user.display_name ?? user.username}
        onLogout={() => void signOut()}
        storageKey="mcp-gateway:sidebar-collapsed"
        header={<Header user={user} />}
      >
        <div
          id="main-content"
          tabIndex={-1}
          className="scrollbar-thin flex-1 p-4 outline-none lg:p-6"
        >
          {children}
        </div>
      </AppLayout>
    </WorkspaceProvider>
  );
}
