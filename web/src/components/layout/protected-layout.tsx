import { Navigate, Outlet } from "@tanstack/react-router";
import { Spinner } from "@ui";
import { useMe } from "../../api/hooks";
import { GatewayAppLayout } from "./gateway-app-layout";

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
    <GatewayAppLayout>
      <Outlet />
    </GatewayAppLayout>
  );
}
