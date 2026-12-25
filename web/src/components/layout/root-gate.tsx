import { Navigate, Outlet, useLocation } from "@tanstack/react-router";
import { ErrorBoundary } from "@ui/ui/ErrorBoundary";
import { ErrorState } from "@ui/ui/ErrorState";
import { LoadingSpinner } from "@ui/ui/LoadingSpinner";
import { formatApiError } from "../../api/errors";
import { useBootstrapStatus, useMe } from "../../api/hooks";
import { UiRouterBridge } from "./ui-router-bridge";

export function RootGate() {
  const { data, isLoading, isError, error, refetch } = useBootstrapStatus();
  const me = useMe();
  const location = useLocation();

  const isDocs = location.pathname === "/docs" || location.pathname.startsWith("/docs/");
  const isAuthPage = location.pathname === "/login" || location.pathname === "/setup";

  if (isLoading && isAuthPage === false && !isDocs) {
    return <LoadingSpinner fullPage />;
  }

  // Fail closed for protected pages. Auth pages still render so the user can
  // reach login/setup even if the status probe is temporarily unavailable.
  if (isError && isAuthPage === false && !isDocs) {
    return (
      <div className="flex min-h-screen items-center justify-center p-4">
        <ErrorState
          error={error}
          title="Could not check gateway setup status"
          className="max-w-md"
          onRetry={() => void refetch()}
          formatError={(err) => ({
            message: "The admin API is unavailable. Check the connection and try again.",
            detail: formatApiError(err).detail,
          })}
        />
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
      {/* Pathname-keyed: navigating remounts the boundary, so an error on one
          page never sticks when the user moves to another route. */}
      <ErrorBoundary key={location.pathname}>
        <Outlet />
      </ErrorBoundary>
    </UiRouterBridge>
  );
}
