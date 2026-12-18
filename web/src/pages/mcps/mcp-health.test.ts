import { afterEach, describe, expect, it, vi } from "vitest";
import type { McpOut } from "../../api/types";
import {
  attentionRank,
  effectiveStatus,
  healthSummary,
  isConnected,
  isRetrying,
  needsAttention,
} from "./mcp-health";

function mcp(overrides: Partial<McpOut>): McpOut {
  const name = overrides.name ?? "alpha";
  return {
    id: 1,
    name,
    description: `${name} service`,
    catalog_key: name,
    endpoint: `http://${name}`,
    enabled: true,
    status: "connected",
    phase: null,
    tool_count: 3,
    last_seen: 1_800_000_000,
    diagnostic: null,
    error: null,
    image: "example/alpha:latest",
    command: [],
    persistent: false,
    data_path: null,
    env: [],
    workspace_id: 1,
    ...overrides,
  } as McpOut;
}

afterEach(() => {
  vi.useRealTimers();
});

const NOW = new Date("2026-01-01T00:00:00Z");
const NOW_SEC = Math.floor(NOW.getTime() / 1000);

describe("isConnected", () => {
  it("is true only for status connected", () => {
    expect(isConnected(mcp({ status: "connected" }))).toBe(true);
    expect(isConnected(mcp({ status: "error" }))).toBe(false);
    expect(isConnected(mcp({ status: null }))).toBe(false);
  });
});

describe("needsAttention", () => {
  it("is false for a disabled MCP even with an error", () => {
    expect(needsAttention(mcp({ enabled: false, status: "error", error: "boom" }))).toBe(false);
  });

  it("is true for error-ish status or phase", () => {
    expect(needsAttention(mcp({ status: "error" }))).toBe(true);
    expect(needsAttention(mcp({ status: "failed" }))).toBe(true);
    expect(needsAttention(mcp({ status: "disconnected" }))).toBe(true);
    expect(needsAttention(mcp({ status: "connecting", phase: "error" }))).toBe(true);
    expect(needsAttention(mcp({ status: "connecting", phase: "failed" }))).toBe(true);
  });

  it("is true for error text or a diagnostic message while not connected", () => {
    expect(needsAttention(mcp({ status: "registered", error: "boom" }))).toBe(true);
    expect(
      needsAttention(
        mcp({ status: "connecting", diagnostic: { message: "refused" } as McpOut["diagnostic"] }),
      ),
    ).toBe(true);
  });

  it("is false for a connected MCP with a diagnostic message", () => {
    expect(
      needsAttention(
        mcp({ status: "connected", diagnostic: { message: "slow" } as McpOut["diagnostic"] }),
      ),
    ).toBe(false);
  });

  it("is false for a healthy MCP", () => {
    expect(needsAttention(mcp({ status: "connected" }))).toBe(false);
  });
});

describe("isRetrying", () => {
  it("is false when disabled or connected", () => {
    expect(isRetrying(mcp({ enabled: false, phase: "connecting" }))).toBe(false);
    expect(isRetrying(mcp({ status: "connected", phase: "retrying" }))).toBe(false);
  });

  it("is true for a future next_retry_at and false for a past one", () => {
    vi.useFakeTimers();
    vi.setSystemTime(NOW);
    expect(isRetrying(mcp({ status: "disconnected", next_retry_at: NOW_SEC + 30 }))).toBe(true);
    expect(isRetrying(mcp({ status: "disconnected", next_retry_at: NOW_SEC - 30 }))).toBe(false);
  });

  it("is true for connecting/retry phases", () => {
    expect(isRetrying(mcp({ status: null, phase: "connecting" }))).toBe(true);
    expect(isRetrying(mcp({ status: null, phase: "reconnecting" }))).toBe(true);
    expect(isRetrying(mcp({ status: null, phase: "retry_wait" }))).toBe(true);
    expect(isRetrying(mcp({ status: null, phase: "backoff" }))).toBe(true);
  });

  it("is true for connecting/registered statuses", () => {
    expect(isRetrying(mcp({ status: "connecting" }))).toBe(true);
    expect(isRetrying(mcp({ status: "registered" }))).toBe(true);
    expect(isRetrying(mcp({ status: "disconnected" }))).toBe(false);
  });
});

describe("effectiveStatus", () => {
  it("reports disabled regardless of the runtime status", () => {
    expect(effectiveStatus(mcp({ enabled: false, status: "connected" }))).toBe("disabled");
  });

  it("falls back to unknown when enabled without a status", () => {
    expect(effectiveStatus(mcp({ status: "error" }))).toBe("error");
    expect(effectiveStatus(mcp({ status: null }))).toBe("unknown");
  });
});

describe("attentionRank", () => {
  it("orders attention, retrying, other enabled, disabled, connected", () => {
    expect(attentionRank(mcp({ status: "error" }))).toBe(0);
    expect(attentionRank(mcp({ status: null, phase: "connecting" }))).toBe(1);
    expect(attentionRank(mcp({ status: null }))).toBe(2);
    expect(attentionRank(mcp({ enabled: false, status: null }))).toBe(3);
    expect(attentionRank(mcp({ status: "connected" }))).toBe(4);
  });
});

describe("healthSummary", () => {
  it("returns a danger summary when attention is needed", () => {
    expect(
      healthSummary(
        mcp({ status: "error", diagnostic: { message: "boom" } as McpOut["diagnostic"] }),
      ),
    ).toEqual({ text: "boom", tone: "danger" });
    expect(healthSummary(mcp({ status: "error" }))).toEqual({
      text: "Needs attention. Open details for diagnostics and logs.",
      tone: "danger",
    });
  });

  it("returns a warn summary while retrying", () => {
    vi.useFakeTimers();
    vi.setSystemTime(NOW);
    expect(
      healthSummary(mcp({ status: null, phase: "connecting", next_retry_at: NOW_SEC + 90 })),
    ).toEqual({
      text: "Retry in 2 min",
      tone: "warn",
    });
    expect(healthSummary(mcp({ status: null, phase: "connecting" }))).toEqual({
      text: "Connecting or waiting to retry.",
      tone: "warn",
    });
  });

  it("returns a muted summary for disabled rows", () => {
    expect(healthSummary(mcp({ enabled: false, status: null }))).toEqual({
      text: "Disabled — not exposed to agents.",
      tone: "muted",
    });
  });

  it("returns a muted diagnostic for connected rows and null when healthy", () => {
    expect(
      healthSummary(
        mcp({ status: "connected", diagnostic: { message: "slow" } as McpOut["diagnostic"] }),
      ),
    ).toEqual({ text: "slow", tone: "muted" });
    expect(healthSummary(mcp({ status: "connected" }))).toBeNull();
  });
});
