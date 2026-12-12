import { useLocation } from "@tanstack/react-router";
import { Card, CardBody } from "@ui/ui/Card";
import { ErrorBoundary } from "@ui/ui/ErrorBoundary";
import { type ReactNode, useEffect } from "react";
import { Icon } from "../ui/icon";
import { ToastViewport } from "../ui/toast";

export function AuthLayout({
  title,
  subtitle,
  wide = false,
  children,
}: {
  title: string;
  subtitle?: string;
  wide?: boolean;
  children: ReactNode;
}) {
  const { pathname } = useLocation();

  useEffect(() => {
    document.title = `${title} · mcp-gateway`;
  }, [title]);

  return (
    <div className="flex min-h-screen items-center justify-center bg-bg-app p-4">
      <div className={`w-full ${wide ? "max-w-2xl" : "max-w-sm"}`}>
        <div className="mb-6 flex flex-col items-center gap-2">
          <div className="flex h-11 w-11 items-center justify-center rounded-lg bg-accent-50">
            <Icon name="logo-mark" category="brand" size={24} />
          </div>
          <h1 className="text-lg font-semibold text-fg">{title}</h1>
          {subtitle ? <p className="text-sm text-fg-muted">{subtitle}</p> : null}
        </div>
        <main>
          <Card>
            <CardBody className="flex flex-col gap-4">
              {/* Pathname-keyed so login/setup navigation resets errors. */}
              <ErrorBoundary key={pathname}>{children}</ErrorBoundary>
            </CardBody>
          </Card>
        </main>
      </div>
      <ToastViewport />
    </div>
  );
}
