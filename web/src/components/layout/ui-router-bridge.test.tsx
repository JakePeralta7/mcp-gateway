import {
  createMemoryHistory,
  createRootRoute,
  createRoute,
  createRouter,
  Outlet,
  RouterProvider,
} from "@tanstack/react-router";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useUiNavigate, useUiPathname, useUiRouter, useUiRouterHasProvider } from "@ui/router";
import { describe, expect, it } from "vitest";
import { UiRouterBridge } from "./ui-router-bridge";

function Probe() {
  const pathname = useUiPathname();
  const navigate = useUiNavigate();
  const { Link } = useUiRouter();
  const hasProvider = useUiRouterHasProvider();
  return (
    <>
      <span data-testid="bridge-path">{pathname}</span>
      <span data-testid="bridge-has-provider">{hasProvider ? "yes" : "no"}</span>
      <button type="button" onClick={() => navigate("/target")}>
        go
      </button>
      <Link to="/target">link-go</Link>
      <Link to="/start">link-home</Link>
    </>
  );
}

function renderWithBridgeRouter(initialPath: string) {
  const rootRoute = createRootRoute({
    component: () => (
      <UiRouterBridge>
        <Probe />
        <Outlet />
      </UiRouterBridge>
    ),
  });
  const startRoute = createRoute({
    getParentRoute: () => rootRoute,
    path: "/start",
    component: () => null,
  });
  const targetRoute = createRoute({
    getParentRoute: () => rootRoute,
    path: "/target",
    component: () => null,
  });
  const router = createRouter({
    routeTree: rootRoute.addChildren([startRoute, targetRoute]),
    history: createMemoryHistory({ initialEntries: [initialPath] }),
  });
  return render(<RouterProvider router={router} />);
}

describe("UiRouterBridge", () => {
  it("installs a provider whose pathname follows the TanStack location", async () => {
    renderWithBridgeRouter("/start");
    expect(await screen.findByTestId("bridge-path")).toHaveTextContent("/start");
    expect(screen.getByTestId("bridge-has-provider")).toHaveTextContent("yes");
  });

  it("navigates through the adapter and re-renders with the new pathname", async () => {
    renderWithBridgeRouter("/start");
    const path = await screen.findByTestId("bridge-path");
    expect(path).toHaveTextContent("/start");

    fireEvent.click(screen.getByText("go"));

    await waitFor(() => expect(path).toHaveTextContent("/target"));
  });

  it("renders adapter links as TanStack links that navigate on click", async () => {
    renderWithBridgeRouter("/start");
    const path = await screen.findByTestId("bridge-path");
    expect(path).toHaveTextContent("/start");

    const link = screen.getByText("link-go");
    expect(link).toHaveAttribute("href", "/target");

    fireEvent.click(link);
    await waitFor(() => expect(path).toHaveTextContent("/target"));

    // And back again through the plain-link path of the same adapter.
    fireEvent.click(screen.getByText("link-home"));
    await waitFor(() => expect(path).toHaveTextContent("/start"));
  });
});
