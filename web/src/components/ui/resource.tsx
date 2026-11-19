import type { ReactNode } from "react";
import { useCallback, useState } from "react";
import { errorDetail } from "../../lib/utils";
import { Card, CardBody, CardHeader } from "./card";
import { ConfirmDialog } from "./dialog";
import { DataTable, type Column } from "./table";
import { useToast } from "./toast";

/** Runs an async action with consistent success/error toasts and a pending flag. */
export function useAsyncAction<A extends unknown[], R>(
  action: (...args: A) => Promise<R>,
  success: string | ((...args: A) => string),
  failure = "Action failed",
) {
  const { toast } = useToast();
  const [pending, setPending] = useState(false);
  const run = useCallback(
    async (...args: A): Promise<R | undefined> => {
      setPending(true);
      try {
        const result = await action(...args);
        toast("success", typeof success === "function" ? success(...args) : success);
        return result;
      } catch (err) {
        toast("error", failure, errorDetail(err));
        return undefined;
      } finally {
        setPending(false);
      }
    },
    [action, failure, success, toast],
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
  title: ReactNode | ((row: T) => ReactNode);
  description: ReactNode | ((row: T) => ReactNode);
  successMessage?: string;
  onDeleted?: () => void;
}) {
  const { toast } = useToast();
  if (!target) return null;
  const row = target;
  return (
    <ConfirmDialog
      open
      onOpenChange={(open) => !open && onClose()}
      title={typeof title === "function" ? title(row) : title}
      description={typeof description === "function" ? description(row) : description}
      loading={mutation.isPending}
      onConfirm={async () => {
        try {
          await mutation.mutateAsync(row.id);
          toast("success", successMessage);
          onDeleted?.();
          onClose();
        } catch (err) {
          toast("error", "Delete failed", errorDetail(err));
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
  rows,
  rowKey,
  loading,
  emptyState,
}: {
  title: string;
  countLabel: string;
  columns: Column<T>[];
  rows: T[];
  rowKey: (row: T) => string | number;
  loading?: boolean;
  emptyState?: ReactNode;
}) {
  return (
    <Card>
      <CardHeader title={title} description={countLabel} />
      <CardBody className="p-0">
        <DataTable
          columns={columns}
          rows={rows}
          rowKey={rowKey}
          loading={loading}
          emptyState={emptyState}
        />
      </CardBody>
    </Card>
  );
}
