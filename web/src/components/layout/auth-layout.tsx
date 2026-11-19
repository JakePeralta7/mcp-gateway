import { Zap } from "lucide-react";
import type { ReactNode } from "react";
import { Card, CardBody } from "../ui/card";

export function AuthLayout({
  title,
  subtitle,
  children,
}: {
  title: string;
  subtitle?: string;
  children: ReactNode;
}) {
  return (
    <div className="flex min-h-screen items-center justify-center bg-bg.app p-4">
      <div className="w-full max-w-sm">
        <div className="mb-6 flex flex-col items-center gap-2">
          <div className="flex h-11 w-11 items-center justify-center rounded-xl bg-accent-600 text-accent-fg">
            <Zap className="h-5 w-5" />
          </div>
          <h1 className="text-lg font-semibold text-fg">{title}</h1>
          {subtitle ? <p className="text-sm text-fg-muted">{subtitle}</p> : null}
        </div>
        <Card>
          <CardBody className="flex flex-col gap-4">{children}</CardBody>
        </Card>
      </div>
    </div>
  );
}
