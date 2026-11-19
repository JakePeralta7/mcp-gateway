import { Link, useLocation } from "@tanstack/react-router";
import { createElement } from "react";
import {
  BookOpen,
  LayoutDashboard,
  PanelLeftClose,
  PanelLeftOpen,
  Settings,
  User,
  Users,
  Zap,
} from "lucide-react";
import { useMe } from "../../api/hooks";
import { Icon, type IconProps } from "../../components/ui/icon";
import { cn } from "../../lib/utils";

interface NavSubItem {
  to: string;
  label: string;
}

type NavItemIcon = React.ComponentType<{ className?: string }> | ({ custom: true } & IconProps);

interface NavItem {
  to: string;
  label: string;
  icon: NavItemIcon;
  end?: boolean;
  subItems?: NavSubItem[];
}

const NAV_ITEMS: NavItem[] = [
  { to: "/", label: "Dashboard", icon: LayoutDashboard, end: true },
  {
    to: "/mcps",
    label: "MCPs",
    icon: { custom: true, name: "server", category: "ui" },
    subItems: [
      { to: "/mcps/catalog", label: "Catalog" },
      { to: "/mcps/configured", label: "Configured" },
    ],
  },
  { to: "/agents", label: "Agents", icon: { custom: true, name: "agent", category: "ui" } },
  { to: "/policies", label: "Policies", icon: { custom: true, name: "policy", category: "ui" } },
  { to: "/workspaces", label: "Workspaces", icon: { custom: true, name: "workspace", category: "ui" } },
  { to: "/audit", label: "Audit", icon: { custom: true, name: "audit", category: "ui" } },
  { to: "/cache", label: "Cache", icon: { custom: true, name: "cache", category: "ui" } },
  { to: "/docs", label: "Docs", icon: BookOpen },
  { to: "/settings", label: "Settings", icon: Settings },
];

/** Items only visible to superadmins (they call `/api/admin/*` endpoints). */
const ADMIN_NAV_ITEMS: NavItem[] = [
  { to: "/users", label: "Users", icon: User },
  { to: "/groups", label: "Groups", icon: Users },
];

export function Sidebar({
  collapsed,
  onToggle,
  onNavigate,
}: {
  collapsed: boolean;
  onToggle: () => void;
  onNavigate?: () => void;
}) {
  const location = useLocation();
  const me = useMe();
  const isAdmin = me.data?.role === "admin";

  const isActive = (to: string, end?: boolean) =>
    end ? location.pathname === to : location.pathname.startsWith(to);

  const renderNavItem = ({ to, label, icon, end, subItems }: NavItem) => {
    const active = isActive(to, end);
    const renderIcon = "custom" in icon
      ? <Icon {...icon} size={16} className={cn("shrink-0", icon.className)} />
      : createElement(icon, { className: "h-4 w-4 shrink-0" });

    return (
      <div key={to}>
        <Link
          to={to}
          onClick={onNavigate}
          title={collapsed ? label : undefined}
          aria-current={active ? "page" : undefined}
          className={cn(
            "flex items-center gap-2.5 rounded-md px-2.5 py-2 text-sm transition-colors",
            active
              ? "bg-accent-50 font-medium text-accent-700"
              : "text-fg-muted hover:bg-bg-muted hover:text-fg",
          )}
        >
          {renderIcon}
          {!collapsed ? <span className="truncate">{label}</span> : null}
        </Link>

        {!collapsed && active && subItems && (
          <div className="ml-2 mt-1 flex flex-col gap-0.5 border-l border-border-default pl-3">
            {subItems.map((subItem) => {
              const subActive = location.pathname === subItem.to;
              return (
                <Link
                  key={subItem.to}
                  to={subItem.to}
                  onClick={onNavigate}
                  aria-current={subActive ? "page" : undefined}
                  className={cn(
                    "flex items-center gap-2 rounded px-3 py-1.5 text-sm transition-colors",
                    subActive
                      ? "bg-accent-50 font-medium text-accent-700"
                      : "text-fg-subtle hover:bg-bg-muted hover:text-fg",
                  )}
                >
                  {subItem.label}
                </Link>
              );
            })}
          </div>
        )}
      </div>
    );
  };

  return (
    <aside
      className={cn(
        "flex h-full shrink-0 flex-col border-r border-border-default bg-bg-surface transition-all duration-base",
        collapsed ? "w-16" : "w-60",
      )}
    >
      <div className="flex h-14 items-center gap-2 border-b border-border-default px-3">
        <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-accent-600 text-accent-fg">
          <Zap className="h-4 w-4" />
        </div>
        {!collapsed ? (
          <span className="truncate text-sm font-semibold text-fg">mcp-gateway</span>
        ) : null}
      </div>

      <nav aria-label="Main navigation" className="flex-1 space-y-1 overflow-y-auto p-2">
        {NAV_ITEMS.map(renderNavItem)}
        {isAdmin ? (
          <>
            <div className="my-2 border-t border-border-default" />
            {ADMIN_NAV_ITEMS.map(renderNavItem)}
          </>
        ) : null}
      </nav>

      <div className="border-t border-border-default p-2">
        <button
          onClick={onToggle}
          className="focus-ring flex w-full items-center gap-2.5 rounded-md px-2.5 py-2 text-sm text-fg-muted hover:bg-bg-muted hover:text-fg"
          title={collapsed ? "Expand sidebar" : "Collapse sidebar"}
          aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
        >
          {collapsed ? (
            <PanelLeftOpen className="h-4 w-4 shrink-0" />
          ) : (
            <>
              <PanelLeftClose className="h-4 w-4 shrink-0" />
              <span>Collapse</span>
            </>
          )}
        </button>
      </div>
    </aside>
  );
}
