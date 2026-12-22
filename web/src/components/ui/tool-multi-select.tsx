import * as PopoverPrimitive from "@radix-ui/react-popover";
import { CheckboxField } from "@ui/ui/FormField";
import { ChevronDown } from "lucide-react";
import { type ReactNode, useId } from "react";

export interface ToolMultiSelectProps {
  tools: string[];
  value: string[];
  /** Explicit wildcard grant; an empty `value` is no longer treated as "all". */
  allTools: boolean;
  onChange: (tools: string[], allTools: boolean) => void;
  disabled?: boolean;
  className?: string;
  /**
   * Why "All tools (*)" cannot be newly selected (e.g. a high-privilege MCP
   * rejects whole-MCP wildcards). An already-selected wildcard stays
   * clickable so it can be removed instead of trapping the edit.
   */
  allToolsDisabledReason?: string;
  "aria-label"?: string;
}

export function ToolMultiSelect({
  tools,
  value,
  allTools,
  onChange,
  disabled,
  className,
  allToolsDisabledReason,
  "aria-label": ariaLabel,
}: ToolMultiSelectProps) {
  const toggleTool = (tool: string) => {
    if (allTools) {
      onChange([tool], false);
    } else if (value.includes(tool)) {
      onChange(
        value.filter((t) => t !== tool),
        false,
      );
    } else {
      onChange([...value, tool], false);
    }
  };

  const toggleAll = () => onChange(value, !allTools);
  const checkboxId = useId();
  // Disable only the transition 0 -> 1: a legacy wildcard must stay
  // interactive so a policy saved before the guard can still be repaired.
  const allToolsBlocked = Boolean(allToolsDisabledReason) && !allTools;
  const allToolsReasonId = allToolsDisabledReason ? `${checkboxId}-all-reason` : undefined;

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
        {/* Portaled to body, so it must match the dialog layer to paint above it. */}
        <PopoverPrimitive.Content
          align="start"
          sideOffset={6}
          className="z-modal min-w-56 rounded-lg border border-border-default bg-bg-surface p-1 shadow-lg"
        >
          <fieldset
            disabled={allToolsBlocked}
            aria-describedby={allToolsReasonId}
            className="rounded-md px-2.5 py-2 hover:bg-bg-muted"
          >
            <CheckboxField
              id={`${checkboxId}-all`}
              label="All tools (*)"
              checked={allTools}
              onChange={toggleAll}
            />
            {allToolsDisabledReason ? (
              <p id={allToolsReasonId} className="mt-1 text-xs text-fg-muted">
                {allToolsDisabledReason}
              </p>
            ) : allTools ? (
              <p className="mt-1 text-xs text-fg-muted">
                Grants every tool, including tools added to this MCP later.
              </p>
            ) : null}
          </fieldset>
          {tools.length > 0 ? (
            <div className="max-h-56 overflow-y-auto border-t border-border-default pt-1">
              {tools.map((tool) => (
                <div key={tool} className="rounded-md px-2.5 py-2 hover:bg-bg-muted">
                  <CheckboxField
                    id={`${checkboxId}-${tool}`}
                    label={tool}
                    checked={value.includes(tool)}
                    onChange={() => toggleTool(tool)}
                  />
                </div>
              ))}
            </div>
          ) : (
            <p className="px-2.5 pb-2 pt-1 text-xs text-fg-faint">No tools exposed by this MCP.</p>
          )}
        </PopoverPrimitive.Content>
      </PopoverPrimitive.Portal>
    </PopoverPrimitive.Root>
  );
}
