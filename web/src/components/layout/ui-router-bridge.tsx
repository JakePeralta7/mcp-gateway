import { createLink, useLocation, useNavigate } from "@tanstack/react-router";
import { type RouterAdapter, type RouterLinkComponent, UiRouterProvider } from "@ui/router";
import { type AnchorHTMLAttributes, type ReactNode, useMemo } from "react";

function AnchorLink({ href, children, ...props }: AnchorHTMLAttributes<HTMLAnchorElement>) {
  return (
    <a href={href} {...props}>
      {children}
    </a>
  );
}

/** TanStack-aware link that keeps shared navigation semantics and type safety. */
const TanStackLink = createLink(AnchorLink) as RouterLinkComponent;

/**
 * Installs a TanStack Router adapter for shared `@ui` layouts. The bridge lives
 * below `RouterProvider` because it uses router hooks.
 */
export function UiRouterBridge({ children }: { children: ReactNode }) {
  const location = useLocation();
  const navigate = useNavigate();

  const adapter = useMemo<RouterAdapter>(
    () => ({
      Link: TanStackLink,
      usePathname: () => location.pathname,
      navigate: (to) => {
        void navigate({ to: to as never });
      },
    }),
    [location.pathname, navigate],
  );

  return <UiRouterProvider adapter={adapter}>{children}</UiRouterProvider>;
}
