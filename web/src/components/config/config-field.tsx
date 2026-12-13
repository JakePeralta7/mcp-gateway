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
  const restartBadge = entry.restart_required ? (
    <Badge variant={entry.pending_restart ? "warning" : "neutral"} className="mt-1">
      {entry.pending_restart ? "Restart pending" : "Restart required"}
    </Badge>
  ) : null;

  if (entry.type === "bool") {
    return (
      <div className="flex items-center justify-between gap-4 rounded-lg border border-border-default px-3 py-2">
        <div>
          <label htmlFor={id} className="text-sm font-medium text-fg">
            {entry.label}
          </label>
          {hint ? <p className="text-xs text-fg-muted">{hint}</p> : null}
          {restartBadge}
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
      <Field
        label={
          <span className="inline-flex items-center gap-2">
            {entry.label}
            {restartBadge}
          </span>
        }
        htmlFor={id}
        hint={hint}
        error={error}
      >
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
    <Field
      label={
        <span className="inline-flex items-center gap-2">
          {entry.label}
          {restartBadge}
        </span>
      }
      htmlFor={id}
      hint={hint}
      error={error}
    >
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
