import { Link } from "@tanstack/react-router";
import type { LucideIcon } from "lucide-react";
import { createElement, isValidElement, type ReactElement } from "react";
import { Card } from "./card";

type StatCardLink = "/mcps" | "/agents" | "/policies" | "/audit" | "/cache";
type StatCardIcon = LucideIcon | ReactElement;

function renderIcon(icon: StatCardIcon) {
  return isValidElement(icon)
    ? icon
    : createElement(icon, { size: 16, "aria-hidden": true });
}

export function StatCard({
  label,
  value,
  icon,
  hint,
  to,
  loading,
  error,
}: {
  label: string;
  value: string | number;
  icon?: StatCardIcon;
  hint?: string;
  to?: StatCardLink;
  loading?: boolean;
  error?: string;
}) {
  const body = (
    <Card className={to ? "h-full p-4 transition-colors hover:bg-bg-muted" : "h-full p-4"}>
      <div className="flex items-center justify-between">
        <p className="text-sm font-medium text-fg-muted">{label}</p>
        {icon ? <span className="shrink-0 text-fg-subtle">{renderIcon(icon)}</span> : null}
      </div>
      {loading ? (
        <span
          className="mt-2 block h-8 w-14 animate-pulse rounded bg-bg-muted"
          aria-label={`Loading ${label}`}
        />
      ) : (
        <p className="mt-2 text-2xl font-semibold text-fg">{error ? "—" : value}</p>
      )}
      {error ? (
        <p className="mt-1 text-xs text-danger-500">{error}</p>
      ) : hint ? (
        <p className="mt-1 text-xs text-fg-subtle">{hint}</p>
      ) : null}
    </Card>
  );

  if (!to) return body;

  return (
    <Link to={to} className="focus-ring block rounded-lg">
      {body}
    </Link>
  );
}
