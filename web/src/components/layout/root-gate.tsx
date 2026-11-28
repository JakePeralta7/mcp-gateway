import { Navigate, Outlet, useLocation } from "@tanstack/react-router";
import { AlertTriangle } from "lucide-react";
import { useBootstrapStatus, useMe } from "../../api/hooks";
import { formatApiError } from "../../lib/utils";
import { Button, Spinner } from "@ui";
import { UiRouterBridge } from "./ui-router-bridge";

export function RootGate() {
  const { data, isLoading, isError, error, refetch } = useBootstrapStatus();
  const me = useMe();
  const location = useLocation();

  const isDocs = location.pathname === "/docs" || location.pathname.startsWith("/docs/");
  const isAuthPage = location.pathname === "/login" || location.pathname === "/setup";

  if (isLoading && isAuthPage === false && !isDocs) {
    return (
      <div className="flex h-screen items-center justify-center">
        <Spinner />
      </div>
    );
  }

  // Fail closed for protected pages. Auth pages still render so the user can
  // reach login/setup even if the status probe is temporarily unavailable.
  if (isError && isAuthPage === false && !isDocs) {
    return (
      <div className="flex h-screen items-center justify-center p-4">
        <div role="alert" className="flex max-w-md flex-col items-start gap-3 rounded-lg border border-border-default bg-bg-surface p-5">
          <div className="flex items-center gap-2 text-sm font-medium text-danger-500">
            <AlertTriangle className="h-4 w-4" aria-hidden="true" />
            Could not check gateway setup status
          </div>
          <p className="text-sm text-fg-muted">
            The admin API is unavailable. Check the connection and try again.
          </p>
          <Button size="sm" variant="secondary" onClick={() => void refetch()}>
            Retry
          </Button>
          {formatApiError(error).detail ? (
            <details className="text-xs text-fg-subtle">
              <summary className="cursor-pointer">Technical details</summary>
              <pre className="mt-1 whitespace-pre-wrap">{formatApiError(error).detail}</pre>
            </details>
          ) : null}
        </div>
      </div>
    );
  }

  const needsBootstrap = data?.needs_bootstrap ?? false;
  const setupCompleted = data?.setup_completed ?? false;

  if (!isError) {
    const isSetup = location.pathname === "/setup";
    if (needsBootstrap && !isSetup && !isDocs) {
      return <Navigate to="/setup" replace />;
    }
    if (
      !needsBootstrap &&
      !setupCompleted &&
      me.data?.role === "admin" &&
      location.pathname === "/"
    ) {
      // Admins land in the unfinished wizard from the dashboard. Other pages
      // stay reachable so upgrades don't lock non-admin users out.
      return <Navigate to="/setup" replace />;
    }
    if (!needsBootstrap && setupCompleted && isSetup) {
      // Bootstrap issued a session; the dashboard will redirect to login if not.
      return <Navigate to="/" replace />;
    }
  }

  return (
    <UiRouterBridge>
      <Outlet />
    </UiRouterBridge>
  );
}
