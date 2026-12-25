import { Button } from "@ui/ui/Button";
import { Dialog } from "@ui/ui/Dialog";
import { Field, Input } from "@ui/ui/FormField";
import { useState } from "react";
import { formatApiError } from "../../api/errors";
import type { SkillSourceOut } from "../../api/skills";

export function SkillSourceRotateDialog({
  source,
  pending,
  onClose,
  onRotate,
}: {
  source: SkillSourceOut;
  pending: boolean;
  onClose: () => void;
  onRotate: (credential: string) => Promise<void>;
}) {
  const [credential, setCredential] = useState("");
  const [error, setError] = useState<string | null>(null);

  const submit = async () => {
    setError(null);
    if (!credential.trim()) {
      setError("Enter the new access token.");
      return;
    }
    try {
      await onRotate(credential);
    } catch (err) {
      const { message, detail } = formatApiError(err);
      setError(detail ? `${message}\n${detail}` : message);
    }
  };

  return (
    <Dialog
      open
      onOpenChange={(open) => !open && onClose()}
      title={`Rotate credential · ${source.label}`}
      description="The new token replaces the stored one immediately. It is write-only and never shown again."
      footer={
        <div className="flex justify-end gap-2">
          <Button variant="secondary" disabled={pending} onClick={onClose}>
            Cancel
          </Button>
          <Button loading={pending} onClick={() => void submit()}>
            Rotate credential
          </Button>
        </div>
      }
    >
      <div className="flex flex-col gap-4">
        {error ? (
          <div
            role="alert"
            className="whitespace-pre-line rounded-lg border border-danger-500/40 bg-danger-500/10 p-3 text-sm text-danger-700"
          >
            {error}
          </div>
        ) : null}
        <p className="text-sm text-fg-muted">
          Current token hint:{" "}
          <code className="font-mono text-xs">{source.credential_hint ?? "none stored"}</code>
        </p>
        <Field
          label="New access token"
          htmlFor="rotate-source-credential"
          hint="Encrypted at rest; only a masked hint is returned afterwards."
        >
          <Input
            id="rotate-source-credential"
            type="password"
            autoComplete="new-password"
            value={credential}
            disabled={pending}
            onChange={(e) => setCredential(e.target.value)}
          />
        </Field>
      </div>
    </Dialog>
  );
}
