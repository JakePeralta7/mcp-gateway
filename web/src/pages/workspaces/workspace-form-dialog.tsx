import { useEffect, useState } from "react";
import { useCreateWorkspace, useUpdateWorkspace } from "../../api/hooks";
import type { WorkspaceOut } from "../../api/types";
import { Button } from "../../components/ui/button";
import { Dialog } from "../../components/ui/dialog";
import { Field, Input, Textarea } from "../../components/ui/field";
import { useToast } from "../../components/ui/toast";
import { errorDetail } from "../../lib/utils";
import { useWorkspace } from "../../contexts/workspace-context";

export function WorkspaceFormDialog({
  open,
  onOpenChange,
  workspace,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  workspace?: WorkspaceOut;
}) {
  const { toast } = useToast();
  const { setWorkspace } = useWorkspace();
  const createWorkspace = useCreateWorkspace();
  const updateWorkspace = useUpdateWorkspace();
  const isEdit = workspace !== undefined;
  const [saving, setSaving] = useState(false);

  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (open) {
      setName(workspace?.name ?? "");
      setDescription(workspace?.description ?? "");
      setError(null);
    }
  }, [open, workspace]);

  const onSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    if (!name.trim()) {
      setError("Name is required.");
      return;
    }

    setSaving(true);
    try {
      if (isEdit && workspace) {
        await updateWorkspace.mutateAsync({
          id: workspace.id,
          body: { name: name.trim(), description },
        });
        toast("success", "Workspace updated");
      } else {
        const created = await createWorkspace.mutateAsync({
          name: name.trim(),
          description,
        });
        setWorkspace(created.id);
        toast("success", "Workspace created");
      }
      onOpenChange(false);
    } catch (err) {
      setError(errorDetail(err));
    } finally {
      setSaving(false);
    }
  };

  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      title={isEdit ? "Edit workspace" : "Create workspace"}
      description={
        isEdit
          ? "Update the workspace name and description."
          : "A workspace isolates its MCP servers, roles, and agents from other workspaces."
      }
    >
      <form onSubmit={onSubmit} className="flex flex-col gap-4">
        {error && <p className="text-sm text-danger-500">{error}</p>}

        <Field
          label="Name"
          hint={isEdit ? "Slug cannot be changed after creation." : "A slug is generated automatically."}
        >
          <Input
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="Production"
            disabled={saving}
          />
        </Field>

        <Field label="Description">
          <Textarea
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            placeholder="Describe the purpose of this workspace..."
            disabled={saving}
            rows={3}
          />
        </Field>

        <div className="flex justify-end gap-2 pt-2">
          <Button
            type="button"
            variant="secondary"
            onClick={() => onOpenChange(false)}
            disabled={saving}
          >
            Cancel
          </Button>
          <Button type="submit" disabled={saving}>
            {saving ? "Saving..." : isEdit ? "Update workspace" : "Create workspace"}
          </Button>
        </div>
      </form>
    </Dialog>
  );
}
