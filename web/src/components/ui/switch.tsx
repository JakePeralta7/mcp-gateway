import * as SwitchPrimitive from "@radix-ui/react-switch";
import { forwardRef } from "react";

export const Switch = forwardRef<
  React.ElementRef<typeof SwitchPrimitive.Root>,
  React.ComponentPropsWithoutRef<typeof SwitchPrimitive.Root>
>(({ className, ...props }, ref) => (
  <SwitchPrimitive.Root
    ref={ref}
    className={`focus-ring relative inline-flex h-5 w-9 shrink-0 items-center rounded-full border border-transparent bg-bg-inset transition-colors duration-fast data-[state=checked]:bg-accent-600 ${className ?? ""}`}
    {...props}
  >
    <SwitchPrimitive.Thumb className="pointer-events-none block h-4 w-4 rounded-full bg-bg-surface shadow-sm transition-transform duration-fast data-[state=checked]:translate-x-4 data-[state=unchecked]:translate-x-0" />
  </SwitchPrimitive.Root>
));
Switch.displayName = "Switch";
