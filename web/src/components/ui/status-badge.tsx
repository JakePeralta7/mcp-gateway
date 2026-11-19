import { Badge } from "./badge";

const STATUS_TONES: Record<string, "success" | "danger" | "warn" | "neutral"> = {
  connected: "success",
  error: "danger",
  disconnected: "warn",
  connecting: "warn",
  disabled: "neutral",
  registered: "warn",
};

export function StatusBadge({ status }: { status: string | null }) {
  const s = status ?? "unknown";
  return <Badge tone={STATUS_TONES[s] ?? "neutral"}>{s}</Badge>;
}
