import { Navigate, Outlet } from "@tanstack/react-router";
import { LoadingSpinner } from "@ui/ui/LoadingSpinner";
import { useMe } from "../../api/hooks";
import { GatewayAppLayout } from "./gateway-app-layout";

export function ProtectedLayout() {
  const me = useMe();

  if (me.isLoading) {
    return <LoadingSpinner fullPage />;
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
