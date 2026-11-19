import { cva, type VariantProps } from "class-variance-authority";
import type { HTMLAttributes } from "react";

const badgeVariants = cva(
  "focus-ring inline-flex items-center gap-1 rounded-md border px-2 py-0.5 text-xs font-medium whitespace-nowrap",
  {
    variants: {
      tone: {
        neutral: "border-border-default bg-bg-muted text-fg-muted",
        success: "border-border-default bg-accent-50 text-accent-600",
        danger: "border-danger-500/30 bg-danger-500/10 text-danger-500",
        warn: "border-warn-500/30 bg-warn-500/10 text-warn-500",
      },
    },
    defaultVariants: {
      tone: "neutral",
    },
  },
);

export interface BadgeProps
  extends HTMLAttributes<HTMLSpanElement>,
    VariantProps<typeof badgeVariants> {}

export function Badge({ className, tone, children, ...props }: BadgeProps) {
  return (
    <span className={badgeVariants({ tone, className })} {...props}>
      {children}
    </span>
  );
}
