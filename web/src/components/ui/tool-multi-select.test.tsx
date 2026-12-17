import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Dialog } from "@ui/ui/Dialog";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import { ToolMultiSelect } from "./tool-multi-select";

class ResizeObserverStub {
  observe() {}
  unobserve() {}
  disconnect() {}
}
globalThis.ResizeObserver = ResizeObserverStub as unknown as typeof ResizeObserver;

function DialogHarness({
  onChange,
  onOpenChange,
}: {
  onChange: (tools: string[], allTools: boolean) => void;
  onOpenChange: (open: boolean) => void;
}) {
  const [value, setValue] = useState<string[]>([]);
  const [allTools, setAllTools] = useState(false);
  return (
    <Dialog open onOpenChange={onOpenChange} title="Policy">
      <ToolMultiSelect
        aria-label="Tools for filesystem"
        tools={["read_file", "write_file"]}
        value={value}
        allTools={allTools}
        onChange={(tools, all) => {
          setValue(tools);
          setAllTools(all);
          onChange(tools, all);
        }}
      />
    </Dialog>
  );
}

describe("ToolMultiSelect inside a modal dialog", () => {
  it("keeps the portaled options interactive while the dialog disables outside pointer events", async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    const onOpenChange = vi.fn();
    render(<DialogHarness onChange={onChange} onOpenChange={onOpenChange} />);

    expect(document.body.style.pointerEvents).toBe("none");

    await user.click(screen.getByRole("button", { name: "Tools for filesystem" }));
    const option = await screen.findByRole("checkbox", { name: "read_file" });
    const content = option.closest('[role="dialog"]') as HTMLElement | null;
    expect(content).not.toBeNull();
    // Radix's modal dialog sets body pointer-events: none; the popover must
    // re-enable pointer events on its own portaled layer or clicks pass through.
    expect(content?.style.pointerEvents).toBe("auto");

    await user.click(option);
    expect(onChange).toHaveBeenCalledWith(["read_file"], false);
    expect(option).toBeChecked();
    expect(onOpenChange).not.toHaveBeenCalled();
  });
});
