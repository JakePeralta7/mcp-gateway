import { Outlet } from "@tanstack/react-router";
import { PageHeader } from "@ui";

export function McpsLayout() {
  return (
    <div className="mx-auto flex max-w-6xl flex-col gap-6">
      <PageHeader
        title="MCPs"
        description="Configure and monitor downstream MCP servers exposed through this workspace"
      />
      <Outlet />
    </div>
  );
}
