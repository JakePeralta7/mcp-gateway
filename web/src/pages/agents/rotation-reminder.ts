import type { AgentOut } from "../../api/types";

type RotationReminderFields = Pick<
  AgentOut,
  "age_days" | "auth_type" | "days_until_expiry" | "rotation_due" | "rotation_reasons"
>;

function dayCount(days: number): string {
  return `${days} day${days === 1 ? "" : "s"}`;
}

/**
 * Reminder-only label (D9): names why a key is due for rotation, or null
 * when it is not. OIDC agents authenticate with JWTs, not API keys, so
 * they never get the badge. A due key still authenticates; this is a nudge
 * to rotate, never a block.
 */
export function rotationReminderLabel(agent: RotationReminderFields): string | null {
  if (agent.auth_type === "oidc" || !agent.rotation_due) {
    return null;
  }
  const reasons = agent.rotation_reasons ?? [];
  const parts: string[] = [];
  if (reasons.includes("age_exceeded")) {
    parts.push(`${dayCount(agent.age_days ?? 0)} old`);
  }
  if (reasons.includes("expiring_soon")) {
    parts.push(`expires in ${dayCount(agent.days_until_expiry ?? 0)}`);
  }
  if (reasons.includes("expired")) {
    parts.push("expired");
  }
  return parts.length > 0 ? `Rotation due \u2014 ${parts.join(", ")}` : "Rotation due";
}
