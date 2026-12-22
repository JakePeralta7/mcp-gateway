import {
  createMemoryHistory,
  createRootRoute,
  createRoute,
  createRouter,
  RouterProvider,
} from "@tanstack/react-router";
import { fireEvent, render, screen, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { describe, expect, it, vi } from "vitest";
import { buildNavItems, buildPaletteItems, GatewayAppLayout } from "./gateway-app-layout";
import { UiRouterBridge } from "./ui-router-bridge";

const mocks = vi.hoisted(() => ({ logout: vi.fn() }));

vi.mock("../../api/hooks", () => ({
  useMe: () => ({
    data: { username: "admin", display_name: "Admin", role: "admin" },
    isLoading: false,
  }),
  useConfig: () => ({
    data: { sections: ["general"], section_labels: { general: "General" } },
    isLoading: false,
  }),
  useLogout: () => ({ mutateAsync: mocks.logout }),
}));

vi.mock("../../contexts/workspace-context", () => ({
  WorkspaceProvider: ({ children }: { children: ReactNode }) => <>{children}</>,
}));

vi.mock("./workspace-selector", () => ({
  WorkspaceSelector: () => <span>Workspace selector</span>,
}));

// Keep the nav tree small: the real manifest needs every route registered in
// the test router, while this test only cares about the palette composition.
vi.mock("../../lib/workspace-routes", () => ({
  isWorkspaceScopedPath: () => true,
}));

vi.mock("../../lib/routes", () => ({
  WORKSPACE_SCOPED_PATHS: ["/"],
  visibleNavDefs: () => [
    { path: "/", label: "Dashboard", icon: "dashboard" },
    { path: "/settings", label: "Settings", icon: "settings", dynamic: "settings-sections" },
  ],
}));

function renderLayout() {
  const rootRoute = createRootRoute({
    component: () => (
      <UiRouterBridge>
        <GatewayAppLayout>
          <div>Page content</div>
        </GatewayAppLayout>
      </UiRouterBridge>
    ),
  });
  const routes = ["/", "/docs", "/settings", "/settings/general"].map((to) =>
    createRoute({
      getParentRoute: () => rootRoute,
      path: to,
      component: () => null,
    }),
  );
  const router = createRouter({
    routeTree: rootRoute.addChildren(routes),
    history: createMemoryHistory({ initialEntries: ["/"] }),
  });
  return render(<RouterProvider router={router} />);
}

async function openPalette() {
  fireEvent.click(await screen.findByRole("button", { name: /Search/ }));
  return screen.findByRole("dialog", { name: "Command palette" });
}

describe("GatewayAppLayout command palette", () => {
  it("shows a visible trigger that opens the palette for pointer and touch users", async () => {
    renderLayout();

    expect(await openPalette()).toBeInTheDocument();
  });

  it("strips the sidebar's (unsaved) marker from palette labels", () => {
    const items = buildNavItems(
      true,
      { sections: ["general"], section_labels: { general: "General" } },
      new Set(["general"]),
    );
    const settings = items.find((item) => item.path === "/settings");
    expect(settings?.sub?.[0]?.label).toBe("General (unsaved)");
    expect(buildPaletteItems(items).find((item) => item.to === "/settings/general")?.label).toBe(
      "General",
    );
  });

  it("includes Docs and dynamic Settings sections in the palette entries", async () => {
    renderLayout();
    const dialog = await openPalette();
    const input = within(dialog).getByRole("combobox", { name: "Search commands" });

    fireEvent.change(input, { target: { value: "docs" } });
    expect(within(dialog).getByRole("option", { name: /Docs/ })).toBeInTheDocument();

    fireEvent.change(input, { target: { value: "general" } });
    expect(within(dialog).getByRole("option", { name: /General/ })).toBeInTheDocument();
  });
});
