import { Outlet } from "@tanstack/react-router";
import { PageHeader } from "../../components/ui/page-header";

export function McpsLayout() {
  return (
    <div className="mx-auto flex max-w-6xl flex-col gap-6">
      <PageHeader
        title="MCPs"
        description="Downstream MCP servers exposed by the gateway"
      />

      <Outlet />
    </div>
  );
}
