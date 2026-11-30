import type { ReactNode } from "react";

export interface MobileRecordMeta {
  label: string;
  value: ReactNode;
}

/** Shared stacked card used by list pages below the `md` breakpoint. */
export function MobileRecordCard({
  title,
  subtitle,
  status,
  meta,
  actions,
  children,
  className = "",
}: {
  title: ReactNode;
  subtitle?: ReactNode;
  status?: ReactNode;
  meta?: MobileRecordMeta[];
  actions?: ReactNode;
  children?: ReactNode;
  className?: string;
}) {
  return (
    <div className={`flex flex-col gap-3 px-4 py-4 ${className}`}>
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="truncate font-medium text-fg">{title}</div>
          {subtitle ? <div className="mt-0.5 text-xs text-fg-muted">{subtitle}</div> : null}
        </div>
        {status ? <div className="shrink-0">{status}</div> : null}
      </div>

      {meta && meta.length > 0 ? (
        <dl className="grid grid-cols-2 gap-x-4 gap-y-2 text-xs">
          {meta.map((item) => (
            <div key={item.label} className="min-w-0">
              <dt className="text-fg-faint">{item.label}</dt>
              <dd className="break-words text-fg-muted">{item.value}</dd>
            </div>
          ))}
        </dl>
      ) : null}

      {children}

      {actions ? (
        <div className="flex flex-wrap items-center justify-end gap-1 border-t border-border pt-3">
          {actions}
        </div>
      ) : null}
    </div>
  );
}
