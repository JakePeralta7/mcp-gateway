import { Badge } from "@ui/ui/Badge";
import { Button } from "@ui/ui/Button";
import { Field, Input, Select } from "@ui/ui/FormField";
import { Switch } from "@ui/ui/Switch";
import type { ConfigEntryOut } from "../../api/types";
import { MaskedSecret } from "../ui/masked-secret";

export function displayValue(value: unknown): string {
  if (value == null) return "";
  if (Array.isArray(value)) return value.join(", ");
  return String(value);
}

/**
 * Structural equality for JSON config values (primitives, arrays, objects).
 * Used to decide whether a draft still differs from its baseline or from the
 * effective value.
 */
export function valuesEqual(a: unknown, b: unknown): boolean {
  if (Object.is(a, b)) return true;
  try {
    return JSON.stringify(a) === JSON.stringify(b);
  } catch {
    return false;
  }
}

/** Normalize a `string_list` value to trimmed strings for comparison. */
function listValues(value: unknown): string[] {
  if (Array.isArray(value)) return value.map((item) => String(item).trim());
  if (typeof value === "string") {
    return value
      .split(",")
      .map((item) => item.trim())
      .filter(Boolean);
  }
  return [];
}

/**
 * Compare a draft against a baseline/effective value. `string_list` drafts are
 * edited as comma-separated text while the baseline is an array, so both sides
 * are normalized before comparing; every other type uses structural equality.
 */
export function configValuesEqual(entry: ConfigEntryOut, a: unknown, b: unknown): boolean {
  if (entry.type === "string_list") return valuesEqual(listValues(a), listValues(b));
  return valuesEqual(a, b);
}

const EFFECTIVE_VALUE_MAX_LENGTH = 120;

function truncateValue(text: string): string {
  return text.length > EFFECTIVE_VALUE_MAX_LENGTH
    ? `${text.slice(0, EFFECTIVE_VALUE_MAX_LENGTH - 1)}…`
    : text;
}

/**
 * Human-readable, bounded rendering of an effective value. Returns null for
 * secrets and missing values so callers omit the hint entirely.
 */
export function formatEffectiveValue(entry: ConfigEntryOut, value: unknown): string | null {
  if (entry.secret || value == null) return null;
  if (Array.isArray(value)) {
    if (value.length === 0) return "(empty list)";
    const scalarsOnly = value.every((item) => item == null || typeof item !== "object");
    return truncateValue(scalarsOnly ? value.map(String).join(", ") : JSON.stringify(value));
  }
  if (typeof value === "object") {
    const json = JSON.stringify(value);
    return json == null ? null : truncateValue(json);
  }
  if (typeof value === "boolean") return value ? "true" : "false";
  if (typeof value === "string") return value === "" ? "(empty)" : truncateValue(value);
  return truncateValue(String(value));
}

/**
 * Text of the "Effective now" hint for restart-pending entries: the value still
 * applied to this process differs from the draft. Secret values are never
 * returned.
 */
function effectiveValueHint(entry: ConfigEntryOut, value: unknown): string | null {
  if (!entry.pending_restart || entry.secret) return null;
  const effective = entry.effective_value;
  if (effective == null || configValuesEqual(entry, effective, value)) return null;
  return formatEffectiveValue(entry, effective);
}

/** "Effective now" hint rendered as a sibling of the control (bool branch). */
function EffectiveValueHint({ entry, value }: { entry: ConfigEntryOut; value: unknown }) {
  const formatted = effectiveValueHint(entry, value);
  if (formatted == null) return null;
  return (
    <span className="block text-xs font-normal text-fg-muted">
      Effective now: <span className="font-medium text-fg">{formatted}</span>
    </span>
  );
}

/** Human range hint for numeric fields, e.g. "Range: ≥ 1 and ≤ 65535.". */
export function formatRangeHint(entry: ConfigEntryOut): string | null {
  if (entry.type !== "int" && entry.type !== "float") return null;
  const parts: string[] = [];
  if (entry.minimum != null) {
    parts.push(`${entry.exclusive_minimum ? ">" : "≥"} ${entry.minimum}`);
  }
  if (entry.maximum != null) parts.push(`≤ ${entry.maximum}`);
  if (parts.length === 0) return null;
  return `Range: ${parts.join(" and ")}.`;
}

/** Local validation so invalid numeric drafts never reach the API as `""`. */
export function validateConfigValue(entry: ConfigEntryOut, value: unknown): string | null {
  if (entry.type !== "int" && entry.type !== "float") return null;
  if (value === "" || value == null) return "Enter a number.";
  const number = typeof value === "number" ? value : Number(value);
  if (!Number.isFinite(number)) return "Enter a valid number.";
  if (entry.type === "int" && !Number.isInteger(number)) return "Enter a whole number.";
  const minimum = entry.minimum;
  if (minimum != null) {
    if (entry.exclusive_minimum && number <= minimum) return `Must be greater than ${minimum}.`;
    if (!entry.exclusive_minimum && number < minimum) return `Must be at least ${minimum}.`;
  }
  if (entry.maximum != null && number > entry.maximum) return `Must be at most ${entry.maximum}.`;
  return null;
}

interface ConfigFieldProps {
  entry: ConfigEntryOut;
  value: unknown;
  onChange: (value: unknown) => void;
  error?: string | null;
  /** Hide description/hints in compact wizard layouts. */
  compact?: boolean;
}

/** Typed editor for a single non-secret config entry. */
export function ConfigField({ entry, value, onChange, error, compact = false }: ConfigFieldProps) {
  const id = `config-${entry.key}`;
  const hint = compact ? undefined : entry.description;
  const rangeHint = compact ? null : formatRangeHint(entry);
  const restartBadge = entry.restart_required ? (
    <Badge variant={entry.pending_restart ? "warning" : "neutral"} className="mt-1">
      {entry.pending_restart ? "Restart pending" : "Restart required"}
    </Badge>
  ) : null;
  const effectiveHint = effectiveValueHint(entry, value);
  // Hints render below the control inside Field, not inside its <label>, so they
  // become the input's description rather than part of its accessible name.
  const fieldHint =
    hint || rangeHint || restartBadge || effectiveHint ? (
      <>
        {hint ? <span className="block">{hint}</span> : null}
        {rangeHint ? <span className="block">{rangeHint}</span> : null}
        {restartBadge}
        {effectiveHint ? (
          <span className="block">
            Effective now: <span className="font-medium text-fg">{effectiveHint}</span>
          </span>
        ) : null}
      </>
    ) : undefined;

  if (entry.type === "bool") {
    return (
      <div className="flex items-center justify-between gap-4 rounded-lg border border-border-default px-3 py-2">
        <div className="min-w-0">
          <label htmlFor={id} className="text-sm font-medium text-fg">
            {entry.label}
          </label>
          {hint ? <p className="text-xs text-fg-muted">{hint}</p> : null}
          {restartBadge}
          <EffectiveValueHint entry={entry} value={value} />
        </div>
        <Switch
          id={id}
          checked={Boolean(value)}
          onCheckedChange={(checked) => onChange(checked)}
          aria-label={entry.label}
        />
      </div>
    );
  }

  if (entry.type === "enum") {
    return (
      <Field label={entry.label} htmlFor={id} hint={fieldHint} error={error}>
        <Select id={id} value={String(value ?? "")} onChange={(e) => onChange(e.target.value)}>
          {(entry.choices ?? []).map((choice) => (
            <option key={choice} value={choice}>
              {choice}
            </option>
          ))}
        </Select>
      </Field>
    );
  }

  const inputType = entry.type === "int" || entry.type === "float" ? "number" : "text";
  return (
    <Field label={entry.label} htmlFor={id} hint={fieldHint} error={error}>
      <Input
        id={id}
        type={inputType}
        inputMode={entry.type === "int" || entry.type === "float" ? "decimal" : undefined}
        min={entry.minimum ?? undefined}
        max={entry.maximum ?? undefined}
        step={entry.type === "float" ? "any" : entry.type === "int" ? 1 : undefined}
        aria-invalid={error ? true : undefined}
        value={displayValue(value)}
        onChange={(e) => {
          if (entry.type === "int" || entry.type === "float") {
            const raw = e.target.value;
            if (raw === "") {
              onChange("");
              return;
            }
            const parsed = Number(raw);
            onChange(Number.isFinite(parsed) ? parsed : raw);
            return;
          }
          onChange(e.target.value);
        }}
      />
    </Field>
  );
}

interface SecretConfigRowProps {
  entry: ConfigEntryOut;
  onRotate: () => void;
  onClear?: () => void;
}

/** Metadata-only row for a write-only secret — the value is never rendered. */
export function SecretConfigRow({ entry, onRotate, onClear }: SecretConfigRowProps) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-border-default px-3 py-2">
      <div className="min-w-0">
        <div className="flex items-center gap-2">
          <span className="text-sm font-medium text-fg">{entry.label}</span>
          <MaskedSecret
            configured={entry.configured}
            hint={entry.hint}
            restartRequired={entry.restart_required}
          />
        </div>
        <p className="mt-0.5 text-xs text-fg-muted">{entry.description}</p>
      </div>
      <div className="flex items-center gap-2">
        <Button
          variant="ghost"
          size="xs"
          type="button"
          aria-label={
            entry.configured ? `Rotate secret ${entry.label}` : `Set secret ${entry.label}`
          }
          onClick={onRotate}
        >
          <span className="text-accent-600 hover:text-accent-700">
            {entry.configured ? "Rotate" : "Set"}
          </span>
        </Button>
        {entry.configured && onClear ? (
          <Button
            variant="ghost"
            size="xs"
            type="button"
            aria-label={`Clear secret ${entry.label}`}
            onClick={onClear}
          >
            <span className="text-danger-700">Clear</span>
          </Button>
        ) : null}
      </div>
    </div>
  );
}
