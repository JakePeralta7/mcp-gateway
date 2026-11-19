import { Trash2 } from "lucide-react";
import type { ReactNode } from "react";
import { Button } from "./button";

export function FormSection({
  title,
  icon,
  action,
  children,
}: {
  title: string;
  icon?: ReactNode;
  action?: ReactNode;
  children: ReactNode;
}) {
  return (
    <div>
      <div className="mb-3 flex items-center justify-between">
        <h3 className="text-sm font-medium text-fg">
          {icon}
          {title}
        </h3>
        {action}
      </div>
      {children}
    </div>
  );
}

export function RemoveButton({
  onClick,
  disabled,
  title = "Remove",
}: {
  onClick: () => void;
  disabled?: boolean;
  title?: string;
}) {
  return (
    <Button
      type="button"
      variant="ghost"
      size="icon"
      onClick={onClick}
      disabled={disabled}
      title={title}
    >
      <Trash2 className="h-4 w-4 text-danger-500" />
    </Button>
  );
}

/** Dialog footer contents; pair with `form="<formId>"` on the submit button. */
export function FormFooter({
  formId,
  onCancel,
  saving,
  submitLabel,
}: {
  formId: string;
  onCancel: () => void;
  saving?: boolean;
  submitLabel: string;
}) {
  return (
    <>
      <Button type="button" variant="secondary" onClick={onCancel} disabled={saving}>
        Cancel
      </Button>
      <Button type="submit" form={formId} loading={saving}>
        {submitLabel}
      </Button>
    </>
  );
}
