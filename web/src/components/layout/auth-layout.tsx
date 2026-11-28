import { Zap } from "lucide-react";
import type { ReactNode } from "react";
import { Card, CardBody } from "@ui";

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
  return (
    <div className="flex min-h-screen items-center justify-center bg-bg-app p-4">
      <div className={`w-full ${wide ? "max-w-2xl" : "max-w-sm"}`}>
        <div className="mb-6 flex flex-col items-center gap-2">
          <div className="flex h-11 w-11 items-center justify-center rounded-lg bg-accent-600 text-accent-fg">
            <Zap className="h-5 w-5" />
          </div>
          <h1 className="text-lg font-semibold text-fg">{title}</h1>
          {subtitle ? <p className="text-sm text-fg-muted">{subtitle}</p> : null}
        </div>
        <main>
          <Card>
            <CardBody className="flex flex-col gap-4">{children}</CardBody>
          </Card>
        </main>
      </div>
    </div>
  );
}
