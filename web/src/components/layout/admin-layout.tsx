import { Link, Navigate, Outlet } from "@tanstack/react-router";
import { ShieldAlert } from "lucide-react";
import { useMe } from "../../api/hooks";
import { Spinner } from "@ui";

/**
 * Route guard for superadmin-only pages. The API already rejects non-admins;
 * this avoids showing a page full of 403 errors in the browser.
 */
export function AdminLayout() {
  const me = useMe();

  if (me.isLoading) {
    return (
      <div className="flex h-screen items-center justify-center">
        <Spinner />
      </div>
    );
  }

  if (me.data?.role !== "admin") {
    if (me.isError || !me.data) return <Navigate to="/login" replace />;
    return (
      <div className="mx-auto flex max-w-md flex-col items-center gap-4 py-20 text-center">
        <ShieldAlert className="h-10 w-10 text-fg-muted" />
        <h1 className="text-lg font-semibold text-fg">Admin access required</h1>
        <p className="text-sm text-fg-muted">
          This page is limited to superadmins. Ask an administrator if you need access.
        </p>
        <Link to="/" className="text-sm font-medium text-accent-600 hover:underline">
          Back to dashboard
        </Link>
      </div>
    );
  }

  return <Outlet />;
}
