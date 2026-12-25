import { useLocation, useNavigate } from "@tanstack/react-router";
import { AppLayout } from "@ui/layout/AppLayout";
import type { NavFooterLink, NavItem, NavSubItem } from "@ui/layout/Nav";
import { Button } from "@ui/ui/Button";
import type { PaletteItem } from "@ui/ui/CommandPalette";
import { LoadingSpinner } from "@ui/ui/LoadingSpinner";
import { BookOpen, LayoutDashboard, Moon, Settings, Sun, UserRound, Users } from "lucide-react";
import { type ComponentType, type ReactNode, useCallback, useEffect } from "react";
import { toast } from "sonner";
import { formatApiError } from "../../api/errors";
import { useConfig, useLogout, useMe } from "../../api/hooks";
import type { ConfigListOut } from "../../api/types";
import { SettingsDraftProvider, useSettingsDraft } from "../../contexts/settings-draft-context";
import { useIsDark, useTheme } from "../../contexts/theme";
import { WorkspaceProvider } from "../../contexts/workspace-context";
import { REPOSITORY_ICON_DARK_URL, REPOSITORY_ICON_URL, type UiIconName } from "../../lib/icons";
import { pageTitleFor } from "../../lib/page-title";
import { type NavIcon, visibleNavDefs } from "../../lib/routes";
import {
  settingsSectionLabel,
  settingsSectionPath,
  stripUnsavedSuffix,
} from "../../lib/settings-sections";
import { isWorkspaceScopedPath } from "../../lib/workspace-routes";
import { Icon } from "../ui/icon";
import { WorkspaceSelector } from "./workspace-selector";

type NavIconProps = { className?: string; size?: number };

function UiNavIcon({ name, className, size = 16 }: NavIconProps & { name: UiIconName }) {
  return <Icon name={name} size={size} className={className} />;
}

/**
 * One stable component per first-party UI icon, defined once at module level.
 * Defining these inside a factory or render would give each call a new
 * component identity and remount the icon subtree (losing its loaded SVG).
 */
const UI_NAV_ICONS: Record<UiIconName, ComponentType<NavIconProps>> = {
  agent: (props) => <UiNavIcon name="agent" {...props} />,
  audit: (props) => <UiNavIcon name="audit" {...props} />,
  cache: (props) => <UiNavIcon name="cache" {...props} />,
  database: (props) => <UiNavIcon name="database" {...props} />,
  lock: (props) => <UiNavIcon name="lock" {...props} />,
  policy: (props) => <UiNavIcon name="policy" {...props} />,
  server: (props) => <UiNavIcon name="server" {...props} />,
  shield: (props) => <UiNavIcon name="shield" {...props} />,
  tool: (props) => <UiNavIcon name="tool" {...props} />,
  workspace: (props) => <UiNavIcon name="workspace" {...props} />,
};

interface NavLike {
  path: string;
  label: string;
  icon?: NavIcon;
  dynamic?: "settings-sections";
  children?: NavLike[];
}

type SettingsConfig = Pick<ConfigListOut, "sections" | "section_labels"> | undefined;

function navIconComponent(name: NavIcon | undefined) {
  if (!name) return undefined;
  switch (name) {
    case "dashboard":
      return LayoutDashboard;
    case "settings":
      return Settings;
    case "user":
      return UserRound;
    case "users":
      return Users;
    case "docs":
      return BookOpen;
    default:
      return UI_NAV_ICONS[name];
  }
}

function navSubItems(
  def: NavLike,
  config: SettingsConfig,
  dirtySections: ReadonlySet<string>,
): NavSubItem[] {
  const children = [...(def.children ?? [])];
  if (def.dynamic === "settings-sections" && config) {
    children.unshift(
      ...config.sections.map((section) => ({
        path: settingsSectionPath(section),
        label: settingsSectionLabel(section, config.section_labels, dirtySections.has(section)),
      })),
    );
  }
  return children.map((child) => ({
    path: child.path,
    label: child.label,
    ...(child.icon ? { icon: navIconComponent(child.icon) } : {}),
  }));
}

function toNavItem(
  def: NavLike,
  config: SettingsConfig,
  dirtySections: ReadonlySet<string>,
): NavItem {
  const sub = navSubItems(def, config, dirtySections);
  return {
    path: def.path,
    label: def.label,
    icon: navIconComponent(def.icon) ?? UI_NAV_ICONS.tool,
    ...(sub.length ? { sub } : {}),
  };
}

export function buildNavItems(
  isAdmin: boolean,
  config: SettingsConfig,
  dirtySections: ReadonlySet<string> = new Set(),
): NavItem[] {
  return visibleNavDefs(isAdmin).map((def) => toNavItem(def, config, dirtySections));
}

/**
 * Palette entries: every nav leaf (including dynamic settings sections and
 * their parent hubs), plus the footer Docs link that is not part of the nav
 * tree. Parent routes with children are not leaves, so they are added
 * explicitly to keep e.g. Settings itself reachable.
 */
export function buildPaletteItems(items: NavItem[]): PaletteItem[] {
  const entries: PaletteItem[] = items.flatMap((item) =>
    item.sub
      ? item.sub.map((sub) => ({
          to: sub.path,
          // Dirty markers belong to the sidebar, not to searchable labels.
          label: stripUnsavedSuffix(sub.label),
          icon: sub.icon ?? item.icon,
          parentLabel: item.label,
        }))
      : [{ to: item.path, label: item.label, icon: item.icon }],
  );

  const seen = new Set(entries.map((entry) => entry.to));
  if (!seen.has("/settings") && items.some((item) => item.path === "/settings")) {
    entries.push({
      to: "/settings",
      label: "Settings",
      icon: Settings,
      parentLabel: "Settings",
    });
  }
  if (!seen.has("/docs")) {
    entries.push({ to: "/docs", label: "Docs", icon: BookOpen, parentLabel: "Help" });
  }
  return entries;
}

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
    href: "/docs",
    label: "Docs",
    title: "Open documentation",
    icon: <BookOpen className="h-4 w-4" />,
    internal: true,
  },
  {
    href: "https://github.com/JakePeralta7/mcp-gateway",
    label: "GitHub",
    title: "View on GitHub",
    icon: <RepositoryIcon />,
  },
];

function useSignOut() {
  const navigate = useNavigate();
  const logout = useLogout();

  return useCallback(async () => {
    try {
      await logout.mutateAsync();
      navigate({ to: "/login" });
      toast.success("Signed out");
    } catch (err) {
      const { message } = formatApiError(err);
      toast.error("Could not sign out", { description: message });
    }
  }, [logout, navigate]);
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
        <Button
          variant="ghost"
          size="icon"
          type="button"
          onClick={toggleTheme}
          title={dark ? "Switch to light theme" : "Switch to dark theme"}
          aria-label={dark ? "Switch to light theme" : "Switch to dark theme"}
        >
          {dark ? <Sun size={18} /> : <Moon size={18} />}
        </Button>
      </div>
    </header>
  );
}

/** Gateway-specific composition of the shared, router-agnostic AppLayout. */
export function GatewayAppLayout({ children }: { children: ReactNode }) {
  return (
    <SettingsDraftProvider>
      <GatewayAppLayoutContent>{children}</GatewayAppLayoutContent>
    </SettingsDraftProvider>
  );
}

function GatewayAppLayoutContent({ children }: { children: ReactNode }) {
  const me = useMe();
  const config = useConfig({ enabled: me.data?.role === "admin" });
  const signOut = useSignOut();
  const location = useLocation();
  const { dirtySections } = useSettingsDraft();

  // The docs reader owns its own title from page frontmatter.
  useEffect(() => {
    if (location.pathname.startsWith("/docs")) return;
    const page = pageTitleFor(location.pathname, config.data?.section_labels);
    document.title = page ? `${page} · mcp-gateway` : "mcp-gateway";
  }, [location.pathname, config.data?.section_labels]);

  if (me.isLoading) return <LoadingSpinner fullPage />;

  if (!me.data) return <>{children}</>;

  const user = me.data;
  const items = buildNavItems(user.role === "admin", config.data, dirtySections);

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
        paletteItems={buildPaletteItems(items)}
        showCommandPaletteTrigger
        header={<Header />}
      >
        {children}
      </AppLayout>
    </WorkspaceProvider>
  );
}
