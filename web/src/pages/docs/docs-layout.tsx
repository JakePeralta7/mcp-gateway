import { Outlet } from "@tanstack/react-router";
import { useMe } from "../../api/hooks";
import { GatewayAppLayout } from "../../components/layout/gateway-app-layout";
import { InstanceUrlProvider } from "../../docs/context";
import { PublicDocsShell } from "./public-shell";

/**
 * Docs shell: embedded in the admin UI when signed in, standalone (and public)
 * when anonymous. Both render the same page content.
 */
export function DocsLayout() {
  const me = useMe();

  const content = me.data ? (
    <GatewayAppLayout>
      <Outlet />
    </GatewayAppLayout>
  ) : (
    <PublicDocsShell>
      <Outlet />
    </PublicDocsShell>
  );

  return <InstanceUrlProvider>{content}</InstanceUrlProvider>;
}
