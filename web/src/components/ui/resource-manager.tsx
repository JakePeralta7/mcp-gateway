import { PageLayout } from "@ui/layout/PageLayout";
import { Button } from "@ui/ui/Button";
import { Card, CardBody, CardHeader } from "@ui/ui/Card";
import { type Column, DataTable } from "@ui/ui/DataTable";
import { Dialog } from "@ui/ui/Dialog";
import { ApiErrorView } from "@ui/ui/ErrorState";
import { Field, Input, Textarea } from "@ui/ui/FormField";
import { type ChangeEvent, type ReactNode, useRef, useState } from "react";
import { toast } from "sonner";
import { errorDetail } from "../../lib/utils";
import { DeleteDialog } from "./resource";

/** Minimal mutation shape shared by TanStack mutations and local adapters. */
export interface ResourceMutation<TVars> {
  mutateAsync: (variables: TVars) => Promise<unknown>;
  isPending: boolean;
}

/** Minimal query shape a descriptor must expose for the list. */
export interface ResourceQuery<T> {
  data: T[] | undefined;
  isLoading: boolean;
  isError: boolean;
  error: unknown;
  refetch: () => Promise<unknown> | unknown;
}

export interface ResourceField {
  id: string;
  label: string;
  kind?: "text" | "textarea";
  placeholder?: string;
  className?: string;
  required?: boolean;
}

export interface ResourceFileUpload {
  label: string;
  accept: string;
  ariaLabel: string;
  validate: (content: string) => boolean;
  /** Inline validation message shown in the dialog when validate rejects a file (never toasted). */
  invalidMessage: string;
  /** Return the name to use after a file is selected (empty keeps the typed name). */
  deriveName: (file: File, values: Record<string, string>) => string;
}

export interface ResourceManagerDescriptor<T extends { id: number }, TCreate, TDetail> {
  page: {
    title: string;
    subtitle?: string;
    addLabel: string;
    addIcon?: ReactNode;
  };
  list: {
    useList: () => ResourceQuery<T>;
    columns: Column<T>[];
    keyExtractor: (row: T) => string | number;
    cardTitle: string;
    cardDescription?: string;
    caption: string;
    emptyState: ReactNode;
    errorTitle: string;
    actions?: (
      row: T,
      controls: { view: (id: number) => void; remove: (row: T) => void },
    ) => ReactNode;
  };
  create?: {
    useCreate: () => ResourceMutation<TCreate>;
    dialogTitle: string;
    submitLabel: string;
    successToast: string;
    failureToast: string;
    fields: ResourceField[];
    fileUpload?: ResourceFileUpload;
    toInput: (values: Record<string, string>) => TCreate;
    disabled?: (values: Record<string, string>) => boolean;
  };
  remove?: {
    useDelete: () => ResourceMutation<number>;
    title: string | ((row: { id: number; name: string }) => string);
    description: ReactNode | ((row: { id: number; name: string }) => ReactNode);
    successMessage: string;
    target: (row: T) => { id: number; name: string };
  };
  detail?: {
    fetch: (id: number) => Promise<TDetail>;
    title: (detail: TDetail) => ReactNode;
    description?: string;
    failureToast: string;
    content: (detail: TDetail) => ReactNode;
  };
}

/**
 * Descriptor-driven CRUD page shell. Domain pages declare identity, columns,
 * dialogs and messages; this component owns the loading/error/empty state
 * machine and dialog lifecycle so new resources do not copy it.
 */
export function ResourceManagerPage<T extends { id: number }, TCreate, TDetail = never>({
  descriptor,
}: {
  descriptor: ResourceManagerDescriptor<T, TCreate, TDetail>;
}) {
  const list = descriptor.list.useList();
  const deleteMutation = descriptor.remove?.useDelete();
  const [addOpen, setAddOpen] = useState(false);
  const [deleting, setDeleting] = useState<{ id: number; name: string } | null>(null);
  const [viewing, setViewing] = useState<TDetail | null>(null);

  const view = async (id: number) => {
    if (!descriptor.detail) return;
    try {
      setViewing(await descriptor.detail.fetch(id));
    } catch (err) {
      toast.error(descriptor.detail.failureToast, { description: errorDetail(err) });
    }
  };

  const columns: Column<T>[] = [
    ...descriptor.list.columns,
    ...(descriptor.list.actions
      ? [
          {
            id: "actions",
            header: "",
            cell: (row: T) =>
              descriptor.list.actions!(row, {
                view: (id) => void view(id),
                remove: (row) => {
                  if (descriptor.remove) setDeleting(descriptor.remove.target(row));
                },
              }),
          } satisfies Column<T>,
        ]
      : []),
  ];

  return (
    <PageLayout
      title={descriptor.page.title}
      subtitle={descriptor.page.subtitle}
      actions={
        descriptor.create ? (
          <Button size="sm" onClick={() => setAddOpen(true)}>
            {descriptor.page.addIcon}
            {descriptor.page.addLabel}
          </Button>
        ) : undefined
      }
    >
      <Card>
        <CardHeader
          title={descriptor.list.cardTitle}
          description={descriptor.list.cardDescription}
        />
        <CardBody>
          {list.isError ? (
            <ApiErrorView
              error={list.error}
              title={descriptor.list.errorTitle}
              onRetry={() => void list.refetch()}
            />
          ) : (
            <DataTable
              data={list.data ?? []}
              columns={columns}
              keyExtractor={descriptor.list.keyExtractor}
              loading={list.isLoading}
              caption={descriptor.list.caption}
              emptyState={descriptor.list.emptyState}
            />
          )}
        </CardBody>
      </Card>

      {addOpen && descriptor.create ? (
        <ResourceCreateDialog
          spec={descriptor.create}
          refetch={list.refetch}
          onClose={() => setAddOpen(false)}
        />
      ) : null}

      {descriptor.remove && deleteMutation ? (
        <DeleteDialog
          target={deleting}
          onClose={() => setDeleting(null)}
          mutation={deleteMutation}
          title={descriptor.remove.title}
          description={descriptor.remove.description}
          successMessage={descriptor.remove.successMessage}
        />
      ) : null}

      {viewing != null && descriptor.detail ? (
        <Dialog
          open
          onOpenChange={(open) => !open && setViewing(null)}
          title={descriptor.detail.title(viewing)}
          description={descriptor.detail.description}
        >
          {descriptor.detail.content(viewing)}
        </Dialog>
      ) : null}
    </PageLayout>
  );
}

function ResourceCreateDialog<TCreate>({
  spec,
  refetch,
  onClose,
}: {
  spec: NonNullable<ResourceManagerDescriptor<{ id: number }, TCreate, never>["create"]>;
  refetch: () => Promise<unknown> | unknown;
  onClose: () => void;
}) {
  const mutation = spec.useCreate();
  const fileRef = useRef<HTMLInputElement>(null);
  const [values, setValues] = useState<Record<string, string>>(() =>
    Object.fromEntries(spec.fields.map((field) => [field.id, ""])),
  );
  const [fileError, setFileError] = useState<string | null>(null);

  const setValue = (id: string, value: string) =>
    setValues((current) => ({ ...current, [id]: value }));

  const handleFile = async (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    if (!file || !spec.fileUpload) return;
    const content = await file.text();
    if (!spec.fileUpload.validate(content)) {
      // Client-side validation stays inline in the dialog; it is not an action result.
      setFileError(spec.fileUpload.invalidMessage);
      return;
    }
    setFileError(null);
    const name = spec.fileUpload.deriveName(file, values);
    setValues((current) => ({ ...current, ...(name ? { name } : {}), content }));
  };

  const submit = async () => {
    try {
      await mutation.mutateAsync(spec.toInput(values));
      toast.success(spec.successToast);
      void refetch();
      onClose();
    } catch (err) {
      toast.error(spec.failureToast, { description: errorDetail(err) });
    }
  };

  const disabled = spec.disabled
    ? spec.disabled(values)
    : spec.fields.some((field) => field.required && !values[field.id]);

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()} title={spec.dialogTitle}>
      <form
        className="flex flex-col gap-4"
        onSubmit={(event) => {
          event.preventDefault();
          void submit();
        }}
      >
        {spec.fields.map((field) => (
          <Field key={field.id} label={field.label} htmlFor={field.id}>
            {field.kind === "textarea" ? (
              <Textarea
                id={field.id}
                className={field.className}
                value={values[field.id] ?? ""}
                onChange={(event) => setValue(field.id, event.target.value)}
                placeholder={field.placeholder}
                required={field.required}
              />
            ) : (
              <Input
                id={field.id}
                className={field.className}
                value={values[field.id] ?? ""}
                onChange={(event) => setValue(field.id, event.target.value)}
                placeholder={field.placeholder}
                required={field.required}
              />
            )}
          </Field>
        ))}
        {spec.fileUpload ? (
          <div className="flex flex-col gap-2">
            <div className="flex items-center gap-2">
              <Button variant="secondary" type="button" onClick={() => fileRef.current?.click()}>
                {spec.fileUpload.label}
              </Button>
              <Input
                ref={fileRef}
                type="file"
                accept={spec.fileUpload.accept}
                className="hidden"
                aria-label={spec.fileUpload.ariaLabel}
                onChange={(event) => void handleFile(event)}
              />
            </div>
            {fileError ? (
              <p role="alert" className="text-xs text-danger-700">
                {fileError}
              </p>
            ) : null}
          </div>
        ) : null}
        <div className="flex justify-end gap-2">
          <Button variant="secondary" type="button" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" loading={mutation.isPending} disabled={disabled}>
            {spec.submitLabel}
          </Button>
        </div>
      </form>
    </Dialog>
  );
}
