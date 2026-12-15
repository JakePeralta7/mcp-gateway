import { describe, expect, it } from "vitest";
import { rotationReminderLabel } from "./rotation-reminder";

const base = {
  age_days: 120,
  auth_type: "api_key" as const,
  days_until_expiry: null,
  rotation_due: true,
  rotation_reasons: ["age_exceeded"],
};

describe("rotationReminderLabel", () => {
  it("names the age reason for an aged key", () => {
    expect(rotationReminderLabel(base)).toBe("Rotation due \u2014 120 days old");
  });

  it("names the expiry reason with singular/plural days", () => {
    expect(
      rotationReminderLabel({
        ...base,
        age_days: 10,
        days_until_expiry: 6,
        rotation_reasons: ["expiring_soon"],
      }),
    ).toBe("Rotation due \u2014 expires in 6 days");
    expect(
      rotationReminderLabel({
        ...base,
        age_days: 10,
        days_until_expiry: 1,
        rotation_reasons: ["expiring_soon"],
      }),
    ).toBe("Rotation due \u2014 expires in 1 day");
  });

  it("combines age and expiry reasons", () => {
    expect(
      rotationReminderLabel({
        ...base,
        days_until_expiry: 6,
        rotation_reasons: ["age_exceeded", "expiring_soon"],
      }),
    ).toBe("Rotation due \u2014 120 days old, expires in 6 days");
  });

  it("reports an already-expired key", () => {
    expect(rotationReminderLabel({ ...base, age_days: 10, rotation_reasons: ["expired"] })).toBe(
      "Rotation due \u2014 expired",
    );
  });

  it("falls back to a plain label when no reason is named", () => {
    expect(rotationReminderLabel({ ...base, rotation_reasons: [] })).toBe("Rotation due");
  });

  it("returns null when not due or when the agent uses OIDC", () => {
    expect(rotationReminderLabel({ ...base, rotation_due: false })).toBeNull();
    expect(rotationReminderLabel({ ...base, auth_type: "oidc" })).toBeNull();
  });

  it("returns null for a freshly rotated key (age reset to 0, not due)", () => {
    expect(
      rotationReminderLabel({ ...base, age_days: 0, rotation_due: false, rotation_reasons: [] }),
    ).toBeNull();
  });
});
