import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { AuditEntry } from "../../api/types";
import { TimelineSparkline } from "./timeline-sparkline";

function entry(ts: number): AuditEntry {
  return {
    id: `id-${ts}`,
    ts,
    actor_type: "user",
    actor_id: "1",
    actor_name: "tester",
    operation: "tool.call",
    dataset: "tool_activity",
    category: "tool",
    action: "call",
    status: "ok",
    severity: "info",
    reason: null,
    details: null,
    mcp_id: null,
    mcp_name: null,
    tool: null,
    object_type: "tool",
    object_id: null,
    object_name: null,
    duration_ms: null,
    ip: null,
    user_agent: null,
    workspace_id: null,
    summary: "event",
  };
}

// Two events in the first minute bucket, one an hour later (bucket size 60s).
const FIRST_BUCKET = 1_700_000_040;
const SECOND_BUCKET = FIRST_BUCKET + 3600;
const ITEMS = [entry(FIRST_BUCKET), entry(FIRST_BUCKET + 10), entry(SECOND_BUCKET)];

describe("TimelineSparkline", () => {
  it("renders a native button per bucket that filters to that interval", () => {
    const onBucketClick = vi.fn();
    render(<TimelineSparkline items={ITEMS} onBucketClick={onBucketClick} />);

    const buttons = screen.getAllByRole("button", { name: /Filter to events at/ });
    expect(buttons).toHaveLength(2);
    for (const button of buttons) {
      expect(button.tagName).toBe("BUTTON");
      expect(button.getAttribute("type")).toBe("button");
    }

    fireEvent.click(buttons[0]);
    expect(onBucketClick).toHaveBeenCalledWith(FIRST_BUCKET, FIRST_BUCKET + 60);

    fireEvent.click(buttons[1]);
    expect(onBucketClick).toHaveBeenCalledWith(SECOND_BUCKET, SECOND_BUCKET + 60);
  });

  it("renders no interval buttons when filtering is not wired up", () => {
    render(<TimelineSparkline items={ITEMS} />);

    expect(screen.queryAllByRole("button", { name: /Filter to events at/ })).toHaveLength(0);
    expect(screen.queryByText(/use the interval buttons/)).toBeNull();
  });
});
