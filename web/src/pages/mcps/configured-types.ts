export type ActionKey = "toggle" | "preflight" | "test" | "pull" | "reconnect" | "delete";
export type LastOp = {
  kind: "preflight" | "test" | "pull" | "reconnect";
  ok: boolean;
  at: number;
  summary: string;
  detail?: string;
};
