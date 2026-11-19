import { Slot } from "@radix-ui/react-slot";
import {
  forwardRef,
  useId,
  type InputHTMLAttributes,
  type LabelHTMLAttributes,
  type ReactNode,
  type SelectHTMLAttributes,
  type TextareaHTMLAttributes,
} from "react";

export function Field({
  label,
  htmlFor,
  hint,
  error,
  children,
  className,
}: {
  label: ReactNode;
  htmlFor?: string;
  hint?: ReactNode;
  error?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return (
    <div className={`flex flex-col gap-1.5 ${className ?? ""}`}>
      <Label htmlFor={htmlFor}>{label}</Label>
      {children}
      {error ? <p className="text-xs text-danger-500">{error}</p> : null}
      {!error && hint ? <p className="text-xs text-fg-subtle">{hint}</p> : null}
    </div>
  );
}

export function Label({ htmlFor, className, children, ...props }: LabelHTMLAttributes<HTMLLabelElement>) {
  return (
    <label
      htmlFor={htmlFor}
      className={`text-sm font-medium text-fg ${className ?? ""}`}
      {...props}
    >
      {children}
    </label>
  );
}

export interface InputProps extends InputHTMLAttributes<HTMLInputElement> {
  asChild?: boolean;
}

export const Input = forwardRef<HTMLInputElement, InputProps>(
  ({ className, asChild, ...props }, ref) => {
    const Comp = asChild ? Slot : "input";
    return (
      <Comp
        ref={ref}
        className={`focus-ring h-9 w-full rounded-md border border-border-default bg-bg-inset px-3 text-sm text-fg placeholder:text-fg-subtle transition-colors hover:border-border-strong ${className ?? ""}`}
        {...props}
      />
    );
  },
);
Input.displayName = "Input";

export function Select({
  className,
  children,
  ...props
}: SelectHTMLAttributes<HTMLSelectElement>) {
  return (
    <select
      className={`focus-ring h-9 w-full rounded-md border border-border-default bg-bg-inset px-2 text-sm text-fg ${className ?? ""}`}
      {...props}
    >
      {children}
    </select>
  );
}

export function Textarea({
  className,
  ...props
}: TextareaHTMLAttributes<HTMLTextAreaElement>) {
  return (
    <textarea
      className={`focus-ring w-full rounded-md border border-border-default bg-bg-inset px-3 py-2 text-sm text-fg placeholder:text-fg-subtle ${className ?? ""}`}
      {...props}
    />
  );
}

export function useFieldId(): string {
  return useId();
}
