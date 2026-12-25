import { Button } from "@ui/ui/Button";
import { Dialog } from "@ui/ui/Dialog";
import { ApiErrorView } from "@ui/ui/ErrorState";
import { Input } from "@ui/ui/FormField";
import { AlertTriangle, Database } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { errorDetail } from "../../api/errors";
import type { McpOut } from "../../api/types";

/**
 * Delete confirmation for a configured MCP.
 *
 * Persistent MCPs own a Docker data volume, so deleting one destroys data as
 * well as runtime config. Those rows require typing the MCP name; ephemeral
 * rows keep a single, accurate confirmation.
 */
export function McpDeleteDialog({
  target,
  onClose,
  mutation,
  onDeleted,
}: {
  target: McpOut | null;
  onClose: () => void;
  mutation: { mutateAsync: (id: number) => Promise<unknown>; isPending: boolean };
  onDeleted?: () => void;
}) {
  // The parent mounts this per target (keyed by id), so confirm text and any
  // error reset naturally when the dialog moves to another MCP.
  const [confirmName, setConfirmName] = useState("");
  const [error, setError] = useState<unknown>(null);

  if (!target) return null;

  const persistent = target.persistent;
  const nameMatches = confirmName === target.name;
  const canConfirm = !persistent || nameMatches;
  const confirmId = "mcp-delete-confirm";

  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open) {
          setError(null);
          onClose();
        }
      }}
      title={`Delete ${target.name}?`}
      description={
        persistent
          ? "This permanently deletes the MCP container, its runtime configuration and its persistent data. This cannot be undone."
          : "This removes the MCP from this workspace and deletes its container and runtime configuration. Ephemeral MCPs keep no data volume."
      }
      footer={
        <>
          <Button variant="secondary" onClick={onClose} disabled={mutation.isPending}>
            Cancel
          </Button>
          <Button
            variant="danger"
            loading={mutation.isPending}
            disabled={!canConfirm}
            onClick={async () => {
              try {
                await mutation.mutateAsync(target.id);
                toast.success("MCP deleted");
                onDeleted?.();
                onClose();
              } catch (err) {
                setError(err);
                toast.error("Delete failed", { description: errorDetail(err) });
              }
            }}
          >
            {persistent ? "Delete MCP and data" : "Delete MCP"}
          </Button>
        </>
      }
    >
      {error ? (
        <div className="mb-3">
          <ApiErrorView error={error} title="Delete failed" />
        </div>
      ) : null}

      {persistent ? (
        <div className="space-y-3">
          <div className="flex gap-2 rounded-md border border-danger-500/40 bg-danger-500/10 px-3 py-2 text-sm text-fg">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-danger-700" aria-hidden="true" />
            <div>
              <p className="font-medium">Persistent MCP data will be destroyed.</p>
              <ul className="mt-1 list-disc space-y-1 pl-4 text-fg-muted">
                <li>The running container and its runtime configuration.</li>
                <li>The persistent data volume attached to this MCP.</li>
                {target.data_path ? (
                  <li>
                    The persistent data volume, mounted at{" "}
                    <code className="break-all font-mono text-xs text-fg">{target.data_path}</code>{" "}
                    inside the container.
                  </li>
                ) : null}
              </ul>
            </div>
          </div>
          <div>
            <label className="mb-1 block text-sm text-fg-muted" htmlFor={confirmId}>
              Type <span className="font-mono text-fg">{target.name}</span> to confirm
            </label>
            <Input
              id={confirmId}
              value={confirmName}
              autoComplete="off"
              onChange={(event) => setConfirmName(event.target.value)}
              aria-describedby={`${confirmId}-hint`}
            />
            <p id={`${confirmId}-hint`} className="mt-1 text-xs text-fg-muted">
              The name must match exactly. The data volume cannot be recovered after deletion.
              {target.data_path
                ? " The path above is the mount target inside the container, not a host path."
                : " The gateway manages the volume; its mount path was not reported."}
            </p>
          </div>
        </div>
      ) : (
        <div className="flex gap-2 rounded-md border border-border-default bg-bg-muted/40 px-3 py-2 text-sm text-fg-muted">
          <Database className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
          <p>
            This MCP is ephemeral: its container and runtime configuration are deleted, but it has
            no persistent data volume. Nothing else is retained.
          </p>
        </div>
      )}
    </Dialog>
  );
}
