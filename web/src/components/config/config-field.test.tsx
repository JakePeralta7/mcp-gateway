import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { ConfigEntryOut } from "../../api/types";
import { ConfigField, configValuesEqual, formatEffectiveValue } from "./config-field";

function entry(overrides: Partial<ConfigEntryOut>): ConfigEntryOut {
  return {
    key: "key",
    value: "",
    effective_value: "",
    type: "string",
    section: "general",
    section_label: "General",
    description: "",
    label: "Setting",
    order: 1,
    wizard_group: null,
    visible_when: null,
    ui_group: null,
    ui_group_label: null,
    ui_group_order: 0,
    advanced: false,
    default: null,
    secret: false,
    restart_required: false,
    ui_hidden: false,
    optional: false,
    pending_restart: false,
    minimum: null,
    maximum: null,
    exclusive_minimum: false,
    choices: null,
    revision: 1,
    updated_at: null,
    updated_by: null,
    configured: false,
    hint: null,
    ...overrides,
  };
}

describe("ConfigField effective value hint", () => {
  it("shows the applied value when a restart is pending and it differs from the draft", () => {
    render(
      <ConfigField
        entry={entry({
          key: "port",
          label: "Port",
          type: "int",
          value: 9000,
          effective_value: 8000,
          pending_restart: true,
          restart_required: true,
        })}
        value={9000}
        onChange={vi.fn()}
      />,
    );

    expect(screen.getByText(/Effective now:/)).toHaveTextContent("Effective now: 8000");
  });

  it("hides the hint when the draft already matches the effective value", () => {
    render(
      <ConfigField
        entry={entry({
          key: "port",
          label: "Port",
          type: "int",
          value: 8000,
          effective_value: 8000,
          pending_restart: true,
          restart_required: true,
        })}
        value={8000}
        onChange={vi.fn()}
      />,
    );

    expect(screen.queryByText(/Effective now:/)).not.toBeInTheDocument();
  });

  it("hides the hint when no restart is pending", () => {
    render(
      <ConfigField
        entry={entry({
          key: "port",
          label: "Port",
          type: "int",
          value: 9000,
          effective_value: 8000,
          pending_restart: false,
          restart_required: true,
        })}
        value={9000}
        onChange={vi.fn()}
      />,
    );

    expect(screen.queryByText(/Effective now:/)).not.toBeInTheDocument();
  });

  it("hides the hint when effective_value is missing or transiently null", () => {
    for (const effective of [undefined, null]) {
      const { unmount } = render(
        <ConfigField
          entry={entry({
            key: "port",
            label: "Port",
            type: "int",
            value: 9000,
            effective_value: effective,
            pending_restart: true,
            restart_required: true,
          })}
          value={9000}
          onChange={vi.fn()}
        />,
      );
      expect(screen.queryByText(/Effective now:/)).not.toBeInTheDocument();
      unmount();
    }
  });

  it("never renders effective values for secret entries", () => {
    render(
      <ConfigField
        entry={entry({
          key: "oidc_client_secret",
          label: "OIDC client secret",
          secret: true,
          value: "",
          effective_value: "super-secret-effective",
          pending_restart: true,
          restart_required: true,
        })}
        value=""
        onChange={vi.fn()}
      />,
    );

    expect(screen.queryByText(/Effective now:/)).not.toBeInTheDocument();
    expect(screen.queryByText(/super-secret-effective/)).not.toBeInTheDocument();
  });

  it("renders booleans and list values readably", () => {
    const { unmount } = render(
      <ConfigField
        entry={entry({
          key: "flag",
          label: "Flag",
          type: "bool",
          value: true,
          effective_value: false,
          pending_restart: true,
          restart_required: true,
        })}
        value={true}
        onChange={vi.fn()}
      />,
    );
    expect(screen.getByText(/Effective now:/)).toHaveTextContent("Effective now: false");
    unmount();

    render(
      <ConfigField
        entry={entry({
          key: "hosts",
          label: "Hosts",
          type: "string_list",
          value: ["b.example"],
          effective_value: ["a.example", "b.example"],
          pending_restart: true,
          restart_required: true,
        })}
        value={["b.example"]}
        onChange={vi.fn()}
      />,
    );
    expect(screen.getByText(/Effective now:/)).toHaveTextContent(
      "Effective now: a.example, b.example",
    );
  });
});

describe("ConfigField effective hint placement", () => {
  it("renders the effective hint for enum fields too", () => {
    render(
      <ConfigField
        entry={entry({
          key: "log_level",
          label: "Log level",
          type: "enum",
          choices: ["info", "debug"],
          value: "info",
          effective_value: "debug",
          pending_restart: true,
          restart_required: true,
        })}
        value="info"
        onChange={vi.fn()}
      />,
    );

    expect(screen.getByText(/Effective now:/)).toHaveTextContent("Effective now: debug");
  });

  it("keeps the hint and restart badge out of the control's accessible name", () => {
    render(
      <ConfigField
        entry={entry({
          key: "port",
          label: "Port",
          type: "int",
          value: 9000,
          effective_value: 8000,
          pending_restart: true,
          restart_required: true,
        })}
        value={9000}
        onChange={vi.fn()}
      />,
    );

    expect(screen.getByLabelText("Port")).toHaveValue(9000);
    expect(screen.getByText(/Effective now:/)).toBeInTheDocument();
  });
});

describe("ConfigField range hints", () => {
  it("shows inclusive and exclusive numeric bounds as help text", () => {
    const { unmount } = render(
      <ConfigField
        entry={entry({
          key: "port",
          label: "Port",
          type: "int",
          value: 8000,
          minimum: 1,
          maximum: 65535,
        })}
        value={8000}
        onChange={vi.fn()}
      />,
    );
    expect(screen.getByText("Range: ≥ 1 and ≤ 65535.")).toBeInTheDocument();
    unmount();

    render(
      <ConfigField
        entry={entry({
          key: "timeout",
          label: "Timeout",
          type: "float",
          value: 5,
          minimum: 0,
          exclusive_minimum: true,
        })}
        value={5}
        onChange={vi.fn()}
      />,
    );
    expect(screen.getByText("Range: > 0.")).toBeInTheDocument();
  });

  it("omits the range hint for non-numeric fields", () => {
    render(
      <ConfigField
        entry={entry({ key: "name", label: "Name", type: "string", value: "gateway" })}
        value="gateway"
        onChange={vi.fn()}
      />,
    );
    expect(screen.queryByText(/^Range:/)).not.toBeInTheDocument();
  });
});

describe("configValuesEqual", () => {
  const listEntry = entry({ type: "string_list" });

  it("normalizes string_list drafts against array baselines", () => {
    expect(configValuesEqual(listEntry, "a, b", ["a", "b"])).toBe(true);
    expect(configValuesEqual(listEntry, " a ,b ", ["a", "b"])).toBe(true);
    expect(configValuesEqual(listEntry, "", [])).toBe(true);
    expect(configValuesEqual(listEntry, "a,b", ["b", "a"])).toBe(false);
    expect(configValuesEqual(listEntry, "a", ["a", "b"])).toBe(false);
  });

  it("uses structural equality for other types", () => {
    expect(configValuesEqual(entry({ type: "int" }), 8000, 8000)).toBe(true);
    expect(configValuesEqual(entry({ type: "int" }), "8000", 8000)).toBe(false);
    expect(configValuesEqual(entry({ type: "string" }), "", [])).toBe(false);
  });
});

describe("formatEffectiveValue", () => {
  const base = entry({});

  it("formats primitives, lists and objects", () => {
    expect(formatEffectiveValue(base, true)).toBe("true");
    expect(formatEffectiveValue(base, false)).toBe("false");
    expect(formatEffectiveValue(base, 42)).toBe("42");
    expect(formatEffectiveValue(base, "hello")).toBe("hello");
    expect(formatEffectiveValue(base, "")).toBe("(empty)");
    expect(formatEffectiveValue(base, ["a", "b"])).toBe("a, b");
    expect(formatEffectiveValue(base, [])).toBe("(empty list)");
    expect(formatEffectiveValue(base, { retries: 2 })).toBe('{"retries":2}');
  });

  it("returns null for secrets and missing values", () => {
    expect(formatEffectiveValue(entry({ secret: true }), "hidden")).toBeNull();
    expect(formatEffectiveValue(base, null)).toBeNull();
    expect(formatEffectiveValue(base, undefined)).toBeNull();
  });

  it("bounds long values with an ellipsis", () => {
    const formatted = formatEffectiveValue(base, "x".repeat(500));
    expect(formatted).not.toBeNull();
    expect(formatted?.length).toBeLessThanOrEqual(120);
    expect(formatted?.endsWith("…")).toBe(true);
  });
});
