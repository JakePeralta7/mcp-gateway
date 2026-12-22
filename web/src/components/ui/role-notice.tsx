import type { ReactNode } from "react";

/**
 * Explains why a page hides write actions for the current role, and what to
 * do next. Keep the wording tied to the real permission check: never imply an
 * action is available when the backend would reject it.
 */
export function RoleNotice({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div
      role="note"
      className="rounded-md border border-border-default bg-bg-muted/40 px-4 py-3 text-sm text-fg-muted"
    >
      <p className="font-medium text-fg">{title}</p>
      <div className="mt-0.5">{children}</div>
    </div>
  );
}
