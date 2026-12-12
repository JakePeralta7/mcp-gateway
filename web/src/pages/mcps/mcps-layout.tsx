import { Outlet } from "@tanstack/react-router";
import { PageLayout } from "@ui/layout/PageLayout";

export function McpsLayout() {
  return (
    <PageLayout
      title="MCPs"
      subtitle="Configure and monitor downstream MCP servers exposed through this workspace"
    >
      <Outlet />
    </PageLayout>
  );
}
