import * as PopoverPrimitive from "@radix-ui/react-popover";
import { ChevronDown } from "lucide-react";
import { type ReactNode } from "react";

export interface ToolMultiSelectProps {
  tools: string[];
  value: string[];
  /** Explicit wildcard grant; an empty `value` is no longer treated as "all". */
  allTools: boolean;
  onChange: (tools: string[], allTools: boolean) => void;
  disabled?: boolean;
  className?: string;
  "aria-label"?: string;
}

export function ToolMultiSelect({
  tools,
  value,
  allTools,
  onChange,
  disabled,
  className,
  "aria-label": ariaLabel,
}: ToolMultiSelectProps) {
  const toggleTool = (tool: string) => {
    if (allTools) {
      onChange([tool], false);
    } else if (value.includes(tool)) {
      onChange(value.filter((t) => t !== tool), false);
    } else {
      onChange([...value, tool], false);
    }
  };

  const toggleAll = () => onChange(value, !allTools);

  let label: ReactNode;
  if (allTools) {
    label = "All tools (*)";
  } else if (value.length === 1) {
    label = value[0];
  } else {
    label = `${value.length} tools selected`;
  }

  return (
    <PopoverPrimitive.Root>
      <PopoverPrimitive.Trigger asChild>
        <button
          type="button"
          disabled={disabled}
          aria-label={ariaLabel ?? "Tools"}
          title="Tools"
          className={`focus-ring flex h-9 w-full items-center justify-between gap-2 rounded-md border border-border-default bg-bg-inset px-2 text-sm text-fg transition-colors hover:border-border-strong disabled:pointer-events-none disabled:opacity-50 ${className ?? ""}`}
        >
          <span className="truncate">{label}</span>
          <ChevronDown className="h-3.5 w-3.5 shrink-0 text-fg-subtle" />
        </button>
      </PopoverPrimitive.Trigger>
      <PopoverPrimitive.Portal>
        <PopoverPrimitive.Content
          align="start"
          sideOffset={6}
          className="z-50 min-w-[220px] rounded-lg border border-border-default bg-bg-surface p-1 shadow-lg"
        >
          <label className="flex cursor-pointer items-center gap-2 rounded-md px-2.5 py-2 text-sm text-fg outline-none hover:bg-bg-muted">
            <input
              type="checkbox"
              className="h-4 w-4 accent-accent-600"
              checked={allTools}
              onChange={toggleAll}
            />
            All tools (*)
          </label>
          {allTools ? (
            <p className="px-2.5 pb-2 text-xs text-fg-muted">
              Grants every tool, including tools added to this MCP later.
            </p>
          ) : null}
          {tools.length > 0 ? (
            <div className="max-h-56 overflow-y-auto border-t border-border-default pt-1">
              {tools.map((tool) => (
                <label
                  key={tool}
                  className="flex cursor-pointer items-center gap-2 rounded-md px-2.5 py-2 text-sm text-fg outline-none hover:bg-bg-muted"
                >
                  <input
                    type="checkbox"
                    className="h-4 w-4 accent-accent-600"
                    checked={value.includes(tool)}
                    onChange={() => toggleTool(tool)}
                  />
                  <span className="truncate">{tool}</span>
                </label>
              ))}
            </div>
          ) : (
            <p className="px-2.5 pb-2 pt-1 text-xs text-fg-subtle">
              No tools exposed by this MCP.
            </p>
          )}
        </PopoverPrimitive.Content>
      </PopoverPrimitive.Portal>
    </PopoverPrimitive.Root>
  );
}
