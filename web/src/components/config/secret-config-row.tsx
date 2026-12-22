import { Button } from "@ui/ui/Button";
import type { ConfigEntryOut } from "../../api/types";
import { MaskedSecret } from "../ui/masked-secret";

/** Pending draft action for a write-only secret; the value never renders. */
export type SecretDraft =
  { action: "keep" } | { action: "replace"; value: string } | { action: "clear" };

export const KEEP_SECRET: SecretDraft = { action: "keep" };

interface SecretConfigRowProps {
  entry: ConfigEntryOut;
  draft: SecretDraft;
  onEdit: () => void;
  onClear: () => void;
  onCancel: () => void;
}

/**
 * Metadata-only row for a write-only secret. Keep/replace/clear is part of the
 * section draft: the row reports the pending state and the form save applies it
 * under the same discard and leave guard as ordinary fields.
 */
export function SecretConfigRow({ entry, draft, onEdit, onClear, onCancel }: SecretConfigRowProps) {
  const pending = draft.action !== "keep";
  const configured =
    draft.action === "replace" ? true : draft.action === "clear" ? false : entry.configured;
  const pendingHint =
    draft.action === "replace"
      ? "Replacement pending: saved with this section."
      : draft.action === "clear"
        ? "Will be cleared when this section is saved."
        : null;
  return (
    <div
      id={`config-${entry.key}`}
      tabIndex={-1}
      className="focus-ring flex flex-wrap items-center justify-between gap-3 rounded-lg border border-border-default px-3 py-2"
    >
      <div className="min-w-0">
        <div className="flex items-center gap-2">
          <span className="text-sm font-medium text-fg">{entry.label}</span>
          <MaskedSecret
            configured={configured}
            hint={pending ? null : entry.hint}
            restartRequired={entry.restart_required}
          />
        </div>
        <p className="mt-0.5 text-xs text-fg-muted">{entry.description}</p>
        {pendingHint ? (
          <p
            className={
              draft.action === "clear"
                ? "mt-0.5 text-xs text-danger-700"
                : "mt-0.5 text-xs text-accent-700"
            }
          >
            {pendingHint}
          </p>
        ) : null}
      </div>
      <div className="flex items-center gap-2">
        {pending ? (
          <>
            <Button
              variant="ghost"
              size="xs"
              type="button"
              aria-label={`Edit pending secret ${entry.label}`}
              onClick={onEdit}
            >
              <span className="text-accent-600 hover:text-accent-700">
                {draft.action === "clear" ? "Set" : "Edit"}
              </span>
            </Button>
            <Button
              variant="ghost"
              size="xs"
              type="button"
              aria-label={`Cancel pending change to secret ${entry.label}`}
              onClick={onCancel}
            >
              <span className="text-fg-muted">Cancel</span>
            </Button>
          </>
        ) : (
          <>
            <Button
              variant="ghost"
              size="xs"
              type="button"
              aria-label={
                entry.configured ? `Rotate secret ${entry.label}` : `Set secret ${entry.label}`
              }
              onClick={onEdit}
            >
              <span className="text-accent-600 hover:text-accent-700">
                {entry.configured ? "Rotate" : "Set"}
              </span>
            </Button>
            {entry.configured ? (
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
          </>
        )}
      </div>
    </div>
  );
}
