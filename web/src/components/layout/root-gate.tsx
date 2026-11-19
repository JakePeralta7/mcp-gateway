import { Navigate, Outlet, useLocation } from "@tanstack/react-router";
import { useBootstrapStatus } from "../../api/hooks";
import { Spinner } from "../ui/empty-state";

export function RootGate() {
  const { data, isLoading, isError } = useBootstrapStatus();
  const location = useLocation();

  if (isLoading) {
    return (
      <div className="flex h-screen items-center justify-center">
        <Spinner />
      </div>
    );
  }

  const needsBootstrap = data?.needs_bootstrap ?? false;

  if (!isError) {
    // Docs are public, so they must stay reachable before the first admin
    // user is created.
    const isDocs = location.pathname === "/docs" || location.pathname.startsWith("/docs/");
    if (needsBootstrap && location.pathname !== "/setup" && !isDocs) {
      return <Navigate to="/setup" replace />;
    }
    if (!needsBootstrap && location.pathname === "/setup") {
      return <Navigate to="/login" replace />;
    }
  }

  return <Outlet />;
}
