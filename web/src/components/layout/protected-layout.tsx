import { Navigate, Outlet } from "@tanstack/react-router";
import { useMe } from "../../api/hooks";
import { AppShell } from "./app-shell";
import { Spinner } from "../ui/empty-state";

export function ProtectedLayout() {
  const me = useMe();

  if (me.isLoading) {
    return (
      <div className="flex h-screen items-center justify-center">
        <Spinner />
      </div>
    );
  }

  if (me.isError || !me.data) {
    return <Navigate to="/login" replace />;
  }

  return (
    <AppShell user={me.data}>
      <Outlet />
    </AppShell>
  );
}
