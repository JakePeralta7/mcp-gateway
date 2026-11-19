import { useEffect, useState, type ReactNode } from "react";
import { Sidebar } from "./sidebar";
import { TopBar } from "./topbar";
import { WorkspaceProvider } from "../../contexts/workspace-context";
import { cn } from "../../lib/utils";
import type { SessionUserOut } from "../../api/types";

export function AppShell({ user, children }: { user: SessionUserOut; children: ReactNode }) {
  const [collapsed, setCollapsed] = useState(false);
  const [mobileOpen, setMobileOpen] = useState(false);

  // Close the mobile drawer when the viewport grows past the lg breakpoint.
  useEffect(() => {
    const media = window.matchMedia("(min-width: 1024px)");
    const onChange = () => {
      if (media.matches) setMobileOpen(false);
    };
    media.addEventListener("change", onChange);
    return () => media.removeEventListener("change", onChange);
  }, []);

  useEffect(() => {
    if (!mobileOpen) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setMobileOpen(false);
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [mobileOpen]);

  return (
    <WorkspaceProvider>
      <div className="flex h-screen overflow-hidden">
        <a
          href="#main-content"
          className="sr-only focus:not-sr-only focus:fixed focus:left-4 focus:top-4 focus:z-[100] focus:rounded-md focus:bg-bg-surface focus:px-4 focus:py-2 focus:text-sm focus:font-medium focus:text-fg focus:shadow-lg focus:ring-2 focus:ring-border-focus"
        >
          Skip to content
        </a>

        <div className="hidden lg:flex">
          <Sidebar collapsed={collapsed} onToggle={() => setCollapsed((c) => !c)} />
        </div>

        {/* Mobile navigation drawer */}
        <div
          className={cn("fixed inset-0 z-40 lg:hidden", mobileOpen ? "" : "pointer-events-none")}
          aria-hidden={!mobileOpen}
          inert={!mobileOpen}
        >
          <div
            className={cn(
              "absolute inset-0 bg-black/50 transition-opacity duration-fast",
              mobileOpen ? "opacity-100" : "opacity-0",
            )}
            onClick={() => setMobileOpen(false)}
          />
          <div
            className={cn(
              "absolute inset-y-0 left-0 z-50 transition-transform duration-base",
              mobileOpen ? "translate-x-0" : "-translate-x-full",
            )}
          >
            <Sidebar
              collapsed={false}
              onToggle={() => setMobileOpen(false)}
              onNavigate={() => setMobileOpen(false)}
            />
          </div>
        </div>

        <div className="flex min-w-0 flex-1 flex-col">
          <TopBar user={user} onOpenMenu={() => setMobileOpen(true)} />
          <main
            id="main-content"
            tabIndex={-1}
            className="scrollbar-thin flex-1 overflow-y-auto p-4 outline-none lg:p-6"
          >
            {children}
          </main>
        </div>
      </div>
    </WorkspaceProvider>
  );
}
