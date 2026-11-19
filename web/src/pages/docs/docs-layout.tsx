import { Outlet } from "@tanstack/react-router";
import { useMe } from "../../api/hooks";
import { AppShell } from "../../components/layout/app-shell";
import { PublicDocsShell } from "./public-shell";
import { InstanceUrlProvider } from "../../docs/context";

/**
 * Docs shell: embedded in the admin UI when signed in, standalone (and public)
 * when anonymous. Both render the same page content.
 */
export function DocsLayout() {
  const me = useMe();

  const content = me.data ? (
    <AppShell user={me.data}>
      <Outlet />
    </AppShell>
  ) : (
    <PublicDocsShell>
      <Outlet />
    </PublicDocsShell>
  );

  return <InstanceUrlProvider>{content}</InstanceUrlProvider>;
}