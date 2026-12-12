import { Badge } from "@ui/ui/Badge";

/** Metadata-only view of a write-only secret; the value is never rendered. */
export function MaskedSecret({
  configured,
  hint,
  restartRequired = false,
}: {
  configured: boolean;
  hint?: string | null;
  restartRequired?: boolean;
}) {
  return (
    <div className="flex flex-wrap items-center gap-2">
      <code
        role="img"
        className="text-xs tracking-widest text-fg-subtle"
        aria-label="Secret value hidden"
      >
        {configured ? "••••••••" : "—"}
      </code>
      <Badge variant={configured ? "success" : "warning"}>
        {configured ? "Configured" : "Not set"}
      </Badge>
      {hint ? <span className="font-mono text-xs text-fg-muted">ends in {hint}</span> : null}
      {restartRequired ? <Badge variant="warning">Restart required</Badge> : null}
    </div>
  );
}
