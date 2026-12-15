import { Dialog } from "@ui/ui/Dialog";
import { FormFooter, FormSection } from "@ui/ui/Form";
import { Field, Input, Textarea } from "@ui/ui/FormField";
import { lazy, Suspense, useState } from "react";
import type { PolicyOut } from "../../api/types";

const FORM_ID = "policy-form";

// The RHF+zod form body is lazy (T56): statically importing it here would
// pull react-hook-form + zod into the entry chunk, which sits ~11 kB under
// its 725 kB budget. The shell below keeps the Dialog chrome and footer
// (and the page's always-mounted dialog) static, so only opening the dialog
// fetches the form chunk. Same seam shape as Dispatch's lazy subtask form.
const PolicyForm = lazy(() => import("./policy-form"));

/**
 * Static fallback shown while the form chunk loads: same General section
 * geometry and copy as the real form, every control disabled (the shell
 * footer also reports saving, i.e. disabled, until the real form signals
 * readiness). Exported for a cheap direct-render test of the fallback
 * contract.
 */
export function PolicyFormFallback() {
  return (
    <form
      id={FORM_ID}
      onSubmit={(e) => e.preventDefault()}
      className="flex flex-col gap-6"
      aria-busy="true"
    >
      <FormSection title="General">
        <div className="space-y-4">
          <Field label="Name" htmlFor="policy-name">
            <Input id="policy-name" placeholder="Data Exporter" disabled />
          </Field>
          <Field
            label="Description"
            htmlFor="policy-description"
            hint="Describe the purpose of this policy."
          >
            <Textarea
              id="policy-description"
              placeholder="Agents that can export data. Requires admin approval for sensitive operations."
              disabled
              rows={3}
            />
          </Field>
        </div>
      </FormSection>
    </form>
  );
}

export function PolicyFormDialog({
  open,
  onOpenChange,
  policy,
  onSaved,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  policy?: PolicyOut;
  onSaved: () => void;
}) {
  const isEdit = policy !== undefined;
  // Saving lives in the shell because the footer (submit/cancel disabled
  // state) is static chrome; the lazy form reports its saving/ready state
  // up through these setters.
  const [saving, setSaving] = useState(false);
  const [formReady, setFormReady] = useState(false);

  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      title={isEdit ? "Edit policy" : "Create policy"}
      description={
        isEdit
          ? "Update policy name, description, permissions, and security settings."
          : "Create a new policy with tool permissions and security constraints."
      }
      maxWidth="max-w-2xl"
      footer={
        <FormFooter
          formId={FORM_ID}
          onCancel={() => onOpenChange(false)}
          saving={saving || !formReady}
          submitLabel={isEdit ? "Update policy" : "Create policy"}
        />
      }
    >
      {open ? (
        <Suspense fallback={<PolicyFormFallback />}>
          <PolicyForm
            policy={policy}
            onSaved={onSaved}
            onOpenChange={onOpenChange}
            onSavingChange={setSaving}
            onReadyChange={setFormReady}
          />
        </Suspense>
      ) : null}
    </Dialog>
  );
}
