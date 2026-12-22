export type ActionKey = "toggle" | "preflight" | "test" | "pull" | "reconnect" | "delete";
export type LastOp = {
  kind: "preflight" | "test" | "pull" | "reconnect";
  ok: boolean;
  at: number;
  summary: string;
  detail?: string;
  /** Tool names reported by a successful Test connection. */
  tools?: string[];
};

/** Background refetch cadence for the Configured MCPs list while visible. */
export const MCP_REFETCH_INTERVAL_MS = 20_000;
