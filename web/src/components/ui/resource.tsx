import { Card, CardBody, CardHeader } from "@ui/ui/Card";
import { ConfirmDialog } from "@ui/ui/ConfirmDialog";
import { type Column, DataTable } from "@ui/ui/DataTable";
import { ApiErrorView } from "@ui/ui/ErrorState";
import type { ReactNode } from "react";
import { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { errorDetail } from "../../lib/utils";

/** Runs an async action with consistent success/error toasts and a pending flag. */
export function useAsyncAction<A extends unknown[], R>(
  action: (...args: A) => Promise<R>,
  success: string | ((...args: A) => string),
  failure = "Action failed",
) {
  const [pending, setPending] = useState(false);
  const run = useCallback(
    async (...args: A): Promise<R | undefined> => {
      setPending(true);
      try {
        const result = await action(...args);
        toast.success(typeof success === "function" ? success(...args) : success);
        return result;
      } catch (err) {
        toast.error(failure, { description: errorDetail(err) });
        return undefined;
      } finally {
        setPending(false);
      }
    },
    [action, failure, success],
  );
  return { run, pending };
}

/** Shared delete confirmation: mutation, toast and dialog state in one place. */
export function DeleteDialog<T extends { id: number }>({
  target,
  onClose,
  mutation,
  title,
  description,
  successMessage = "Deleted",
  onDeleted,
}: {
  target: T | null;
  onClose: () => void;
  mutation: { mutateAsync: (id: number) => Promise<unknown>; isPending: boolean };
  title: string | ((row: T) => string);
  description: ReactNode | ((row: T) => ReactNode);
  successMessage?: string;
  onDeleted?: () => void;
}) {
  const [error, setError] = useState<unknown>(null);
  useEffect(() => setError(null), [target]);
  if (!target) return null;
  const row = target;
  const resolvedTitle = typeof title === "function" ? title(row) : title;
  const confirmText = resolvedTitle.replace(/\s*\?$/, "").trim();
  return (
    <ConfirmDialog
      open
      onOpenChange={(open) => {
        if (!open) {
          setError(null);
          onClose();
        }
      }}
      title={resolvedTitle}
      confirmLabel={confirmText || "Delete item"}
      description={typeof description === "function" ? description(row) : description}
      error={error ? <ApiErrorView error={error} title="Delete failed" /> : undefined}
      loading={mutation.isPending}
      onConfirm={async () => {
        try {
          await mutation.mutateAsync(row.id);
          toast.success(successMessage);
          onDeleted?.();
          onClose();
        } catch (err) {
          setError(err);
          toast.error("Delete failed", { description: errorDetail(err) });
        }
      }}
    />
  );
}

/** Standard list-page card: header with count plus a data table. */
export function ResourceCard<T>({
  title,
  countLabel,
  columns,
  data,
  keyExtractor,
  loading,
  error,
  onRetry,
  caption,
  emptyState,
  actions,
  isRowExpanded,
  renderExpandedRow,
  renderCard,
  density,
  containerClassName,
}: {
  /** Optional; omit when the page H1 already names the resource. */
  title?: string;
  countLabel: string;
  columns: Column<T>[];
  data: T[];
  keyExtractor: (row: T) => string | number;
  loading?: boolean;
  error?: unknown;
  onRetry?: () => void;
  caption?: string;
  emptyState?: ReactNode;
  actions?: ReactNode;
  isRowExpanded?: (row: T) => boolean;
  renderExpandedRow?: (row: T) => ReactNode;
  renderCard?: (row: T) => ReactNode;
  density?: "comfortable" | "compact";
  containerClassName?: string;
}) {
  return (
    <Card>
      <CardHeader title={title} description={countLabel} actions={actions} />
      <CardBody className="p-0">
        <DataTable
          columns={columns}
          data={data}
          keyExtractor={keyExtractor}
          loading={loading}
          error={error}
          onRetry={onRetry}
          caption={caption ?? title}
          emptyState={emptyState}
          isRowExpanded={isRowExpanded}
          renderExpandedRow={renderExpandedRow}
          renderCard={renderCard}
          density={density}
          containerClassName={containerClassName}
        />
      </CardBody>
    </Card>
  );
}
