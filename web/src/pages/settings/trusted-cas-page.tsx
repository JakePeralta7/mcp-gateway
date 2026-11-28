import { useRef, useState, type ChangeEvent } from "react";
import { Eye, Plus, ShieldCheck, Trash2 } from "lucide-react";
import { useCreateTrustedCA, useDeleteTrustedCA, useTrustedCAs } from "../../api/hooks";
import { getTrustedCA } from "../../api/endpoints";
import type { TrustedCADetailOut } from "../../api/types";
import {
  ApiErrorView,
  Button,
  Card,
  CardBody,
  CardHeader,
  DataTable,
  Dialog,
  EmptyState,
  Field,
  Input,
  PageHeader,
  Textarea,
  type Column,
} from "@ui";
import { DeleteDialog } from "../../components/ui/resource";
import { useToast } from "../../components/ui/toast";
import { errorDetail } from "../../lib/utils";

interface CARow {
  id: number;
  name: string;
  fingerprint: string;
  created_at: string;
}

const caColumns: Column<CARow>[] = [
  { key: "name", header: "Name", render: (row) => row.name },
  {
    key: "fingerprint",
    header: "Fingerprint",
    render: (row) => <code className="text-xs text-fg-muted">{row.fingerprint.slice(0, 16)}…</code>,
  },
  {
    key: "created_at",
    header: "Added",
    render: (row) => new Date(row.created_at).toLocaleDateString(),
  },
];

export function TrustedCAsPage() {
  const { toast } = useToast();
  const cas = useTrustedCAs();
  const deleteCA = useDeleteTrustedCA();

  const [addOpen, setAddOpen] = useState(false);
  const [deleting, setDeleting] = useState<{ id: number; name: string } | null>(null);
  const [viewing, setViewing] = useState<TrustedCADetailOut | null>(null);

  const actionsCol: Column<CARow> = {
    key: "actions",
    header: "",
    render: (row) => (
      <div className="flex items-center gap-1">
        <Button
          variant="ghost"
          size="icon"
          aria-label={`View ${row.name} certificate`}
          title="View certificate"
          onClick={async () => {
            try {
              setViewing(await getTrustedCA(row.id));
            } catch (err) {
              toast("error", "Failed to load CA", errorDetail(err));
            }
          }}
        >
          <Eye className="h-4 w-4" aria-hidden="true" />
        </Button>
        <Button
          variant="ghost"
          size="icon"
          aria-label={`Delete ${row.name}`}
          title="Delete CA"
          onClick={() => setDeleting({ id: row.id, name: row.name })}
        >
          <Trash2 className="h-4 w-4 text-danger-500" aria-hidden="true" />
        </Button>
      </div>
    ),
  };

  return (
    <div className="mx-auto flex max-w-5xl flex-col gap-6">
      <PageHeader
        title="Trusted CA Certificates"
        description="Custom certificate authorities used for TLS verification."
      />

      <Card>
        <CardHeader
          title="Certificates"
          description="CAs used when verifying TLS for OIDC providers and HTTP MCPs."
          actions={
            <Button size="sm" onClick={() => setAddOpen(true)}>
              <Plus className="mr-1.5 h-3.5 w-3.5" aria-hidden="true" />
              Add CA
            </Button>
          }
        />
        <CardBody>
          {cas.isError ? (
            <ApiErrorView
              error={cas.error}
              title="Could not load trusted CAs"
              onRetry={() => void cas.refetch()}
            />
          ) : (
            <DataTable
              rows={cas.data ?? []}
              columns={[...caColumns, actionsCol]}
              rowKey={(r) => r.id}
              loading={cas.isLoading}
              caption="Trusted CA certificates"
              emptyState={
                <EmptyState icon={<ShieldCheck className="h-8 w-8" />} title="No trusted CAs configured" />
              }
            />
          )}
        </CardBody>
      </Card>

      {addOpen ? (
        <AddCADialog
          open={addOpen}
          onOpenChange={setAddOpen}
          onSuccess={() => {
            void cas.refetch();
            setAddOpen(false);
          }}
        />
      ) : null}

      <DeleteDialog
        target={deleting}
        onClose={() => setDeleting(null)}
        mutation={deleteCA}
        title="Delete CA certificate?"
        description={(ca) =>
          `Remove "${ca.name}" from trusted CAs. Future TLS connections using this CA will fail.`
        }
        successMessage="CA deleted"
      />

      {viewing ? (
        <Dialog
          open={!!viewing}
          onOpenChange={(open) => !open && setViewing(null)}
          title={viewing.name}
          description="Certificate details"
        >
          <div className="flex flex-col gap-3">
            <div>
              <p className="text-xs font-medium text-fg-muted">Fingerprint (SHA-256)</p>
              <code className="text-xs break-all text-fg">{viewing.fingerprint}</code>
            </div>
            <div>
              <p className="text-xs font-medium text-fg-muted">Certificate Content</p>
              <pre className="mt-1 max-h-64 overflow-auto rounded-lg bg-bg-muted p-3 text-xs text-fg">
                {viewing.content}
              </pre>
            </div>
          </div>
        </Dialog>
      ) : null}
    </div>
  );
}

function AddCADialog({
  open,
  onOpenChange,
  onSuccess,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onSuccess: () => void;
}) {
  const { toast } = useToast();
  const createCA = useCreateTrustedCA();
  const fileRef = useRef<HTMLInputElement>(null);
  const [name, setName] = useState("");
  const [content, setContent] = useState("");

  const handleFile = async (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    const text = await file.text();
    if (!text.includes("-----BEGIN CERTIFICATE-----")) {
      toast("error", "Invalid file", "File does not appear to be a PEM certificate");
      return;
    }
    setContent(text);
    if (!name) setName(file.name.replace(/\.(pem|crt|cer)$/i, ""));
  };

  const handleSubmit = async () => {
    try {
      await createCA.mutateAsync({ name, content });
      toast("success", "CA added");
      setName("");
      setContent("");
      onSuccess();
    } catch (err) {
      toast("error", "Failed to add CA", errorDetail(err));
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange} title="Add Trusted CA">
      <form
        className="flex flex-col gap-4"
        onSubmit={(e) => {
          e.preventDefault();
          void handleSubmit();
        }}
      >
        <Field label="Name" htmlFor="ca-name">
          <Input
            id="ca-name"
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="e.g. Keycloak Self-Signed CA"
            required
          />
        </Field>
        <Field label="Certificate (PEM)" htmlFor="ca-content">
          <Textarea
            id="ca-content"
            className="h-40 font-mono text-xs"
            value={content}
            onChange={(e) => setContent(e.target.value)}
            placeholder={"-----BEGIN CERTIFICATE-----\n...\n-----END CERTIFICATE-----"}
            required
          />
        </Field>
        <div className="flex items-center gap-2">
          <Button variant="secondary" type="button" onClick={() => fileRef.current?.click()}>
            Upload file
          </Button>
          <input
            ref={fileRef}
            type="file"
            accept=".pem,.crt,.cer"
            className="hidden"
            aria-label="Upload CA certificate file"
            onChange={(e) => void handleFile(e)}
          />
        </div>
        <div className="flex justify-end gap-2">
          <Button variant="secondary" type="button" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button type="submit" loading={createCA.isPending} disabled={!name || !content}>
            Add CA
          </Button>
        </div>
      </form>
    </Dialog>
  );
}
