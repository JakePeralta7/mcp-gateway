import * as DropdownMenu from "@radix-ui/react-dropdown-menu";
import { useLocation, useNavigate } from "@tanstack/react-router";
import { ChevronDown, LogOut, Menu, Moon, Sun, User } from "lucide-react";
import { useLogout } from "../../api/hooks";
import type { SessionUserOut } from "../../api/types";
import { useTheme, useIsDark } from "../../lib/theme";
import { isWorkspaceScopedPath } from "../../lib/workspace-routes";
import { useToast } from "../ui/toast";
import { WorkspaceSelector } from "./workspace-selector";

export function TopBar({
  user,
  onOpenMenu,
}: {
  user: SessionUserOut;
  onOpenMenu: () => void;
}) {
  const navigate = useNavigate();
  const location = useLocation();
  const { toast } = useToast();
  const { setPreference } = useTheme();
  const logout = useLogout();

  const dark = useIsDark();

  const onLogout = async () => {
    await logout.mutateAsync();
    navigate({ to: "/login" });
    toast("success", "Signed out");
  };

  return (
    <header className="flex h-14 shrink-0 items-center justify-between border-b border-border-default bg-bg-surface px-4 lg:px-6">
      <div className="flex items-center gap-2">
        <button
          onClick={onOpenMenu}
          className="focus-ring flex h-8 w-8 items-center justify-center rounded-md text-fg-muted hover:bg-bg-muted hover:text-fg lg:hidden"
          aria-label="Open navigation"
        >
          <Menu className="h-4 w-4" />
        </button>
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
                <User className="h-4 w-4" />
              </span>
              <span className="max-w-[160px] truncate font-medium">{user.username}</span>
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
                onSelect={onLogout}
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
  );
}
