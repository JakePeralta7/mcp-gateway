import { Button } from "@ui/ui/Button";
import { Combobox } from "@ui/ui/Combobox";
import { ApiErrorView } from "@ui/ui/ErrorState";
import { Field, Select } from "@ui/ui/FormField";
import { useState } from "react";

export interface AddMemberOption {
  id: number;
  label: string;
}

export interface AddMemberRole<TRole extends string> {
  value: TRole;
  label?: string;
  disabled?: boolean;
}

/**
 * Shared "pick an existing user + role and add them" form for the workspace
 * sharing and group members dialogs. Owns only the selection state; the
 * caller owns the mutation, toasts and pending flag.
 */
export function AddMemberForm<TRole extends string>({
  idPrefix,
  members,
  roles,
  defaultRole,
  pending,
  loadError,
  onRetry,
  onSubmit,
  memberLabel = "Add user",
  memberPlaceholder = "Select a user…",
  errorTitle = "Could not load users",
  submitLabel = "Add",
  roleSelectClassName,
}: {
  idPrefix: string;
  members: AddMemberOption[];
  roles: AddMemberRole<TRole>[];
  defaultRole: TRole;
  pending: boolean;
  loadError?: unknown;
  onRetry?: () => void;
  onSubmit: (values: { memberId: number; role: TRole }) => Promise<boolean>;
  memberLabel?: string;
  memberPlaceholder?: string;
  errorTitle?: string;
  submitLabel?: string;
  roleSelectClassName?: string;
}) {
  const [selectedMember, setSelectedMember] = useState("");
  const [selectedRole, setSelectedRole] = useState<TRole>(defaultRole);

  return (
    <form
      className="flex flex-col gap-2 sm:flex-row sm:items-end"
      onSubmit={async (e) => {
        e.preventDefault();
        if (!selectedMember) return;
        const added = await onSubmit({ memberId: Number(selectedMember), role: selectedRole });
        if (added) setSelectedMember("");
      }}
    >
      {loadError != null ? (
        <div className="w-full sm:flex-1">
          <ApiErrorView error={loadError} title={errorTitle} onRetry={onRetry} />
        </div>
      ) : (
        <Combobox
          className="w-full sm:flex-1"
          label={memberLabel}
          options={members.map((member) => ({
            value: String(member.id),
            label: member.label,
          }))}
          value={selectedMember}
          onChange={setSelectedMember}
          placeholder={memberPlaceholder}
          emptyMessage="No matching users"
        />
      )}
      <Field label="Role" htmlFor={`${idPrefix}-role`} className="w-full sm:w-auto">
        <Select
          id={`${idPrefix}-role`}
          className={`w-full sm:w-auto ${roleSelectClassName ?? ""}`}
          value={selectedRole}
          onChange={(e) => setSelectedRole(e.target.value as TRole)}
        >
          {roles.map((role) => (
            <option key={role.value} value={role.value} disabled={role.disabled}>
              {role.label ?? role.value}
            </option>
          ))}
        </Select>
      </Field>
      <Button
        type="submit"
        loading={pending}
        disabled={!selectedMember}
        className="w-full sm:w-auto"
      >
        {submitLabel}
      </Button>
    </form>
  );
}
