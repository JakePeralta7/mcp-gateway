import { Link, useLocation } from "@tanstack/react-router";
import { ErrorBoundary } from "@ui/ui/ErrorBoundary";
import { BookOpen, Moon, Sun } from "lucide-react";
import type { ReactNode } from "react";
import { Icon } from "../../components/ui/icon";
import { useIsDark, useTheme } from "../../lib/theme";

/** Minimal chrome for anonymous visitors reading the public docs. */
export function PublicDocsShell({ children }: { children: ReactNode }) {
  const { toggleTheme } = useTheme();
  const dark = useIsDark();
  const { pathname } = useLocation();

  return (
    <div className="flex min-h-screen flex-col bg-bg-app">
      <header className="flex h-14 shrink-0 items-center justify-between border-b border-border-default bg-bg-surface px-4 lg:px-6">
        <Link to="/docs" className="flex items-center gap-2">
          <span className="flex h-8 w-8 items-center justify-center rounded-lg bg-accent-50">
            <Icon name="logo-mark" category="brand" size={18} />
          </span>
          <span className="text-sm font-semibold text-fg">mcp-gateway</span>
          <span className="hidden items-center gap-1 text-sm text-fg-faint sm:flex">
            <BookOpen className="h-3.5 w-3.5" />
            docs
          </span>
        </Link>

        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={toggleTheme}
            className="focus-ring flex h-8 w-8 items-center justify-center rounded-md text-fg-muted hover:bg-bg-muted hover:text-fg"
            title={dark ? "Switch to light theme" : "Switch to dark theme"}
            aria-label={dark ? "Switch to light theme" : "Switch to dark theme"}
          >
            {dark ? <Sun className="h-4 w-4" /> : <Moon className="h-4 w-4" />}
          </button>
          <Link
            to="/login"
            className="focus-ring rounded-md px-3 py-1.5 text-sm font-medium text-accent-600 hover:bg-bg-muted"
          >
            Sign in
          </Link>
        </div>
      </header>

      <main className="mx-auto w-full max-w-6xl flex-1 px-4 py-6 lg:px-6">
        {/* Pathname-keyed so navigating to another docs page resets errors. */}
        <ErrorBoundary key={pathname}>{children}</ErrorBoundary>
      </main>
    </div>
  );
}
