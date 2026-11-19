import { useRef, useState } from "react";
import { Eye, Plus, ShieldCheck, Trash2, Settings as SettingsIcon, Save } from "lucide-react";
import { useCreateTrustedCA, useDeleteTrustedCA, useTrustedCAs, useSettings, useUpdateSetting } from "../../api/hooks";
import { getTrustedCA } from "../../api/endpoints";
import type { TrustedCADetailOut, SettingOut } from "../../api/types";
import { Button } from "../../components/ui/button";
import { Card, CardBody, CardHeader } from "../../components/ui/card";
import { Dialog } from "../../components/ui/dialog";
import { EmptyState } from "../../components/ui/empty-state";
import { Field, Input, Textarea } from "../../components/ui/field";
import { PageHeader } from "../../components/ui/page-header";
import { DeleteDialog } from "../../components/ui/resource";
import { DataTable, type Column } from "../../components/ui/table";
import { useToast } from "../../components/ui/toast";
import { errorDetail } from "../../lib/utils";

interface CARow {
  id: number;
  name: string;
  fingerprint: string;
  created_at: string;
}

interface SettingRow {
  key: string;
  value: string;
  description: string;
}

function LoadError({ label, error, onRetry }: { label: string; error: unknown; onRetry: () => void }) {
  return (
    <div role="alert" className="flex flex-col items-start gap-2 py-6">
      <p className="text-sm font-medium text-danger-500">Could not load {label}</p>
      <p className="text-sm text-fg-muted">{errorDetail(error)}</p>
      <Button size="sm" variant="secondary" onClick={onRetry}>
        Try again
      </Button>
    </div>
  );
}

const SETTING_DESCRIPTIONS: Record<string, string> = {
  rbac_cache_ttl: "Grant cache TTL in seconds (default: 300)",
  db_retry_max_attempts: "Max retry attempts for transient DB errors (default: 3)",
  db_retry_base_delay_ms: "Base delay for DB retry exponential backoff in milliseconds (default: 100)",
  db_retry_max_delay_ms: "Max delay for DB retry exponential backoff in milliseconds (default: 5000)",
};

const columns: Column<CARow>[] = [
  { key: "name", header: "Name", render: (row) => row.name },
  {
    key: "fingerprint",
    header: "Fingerprint",
    render: (row) => (
      <code className="text-xs text-fg-muted">{row.fingerprint.slice(0, 16)}…</code>
    ),
  },
  {
    key: "created_at",
    header: "Added",
    render: (row) => new Date(row.created_at).toLocaleDateString(),
  },
];

export function SettingsPage() {
  const { toast } = useToast();
  const cas = useTrustedCAs();
  const settings = useSettings();
  const updateSetting = useUpdateSetting();
  const deleteCA = useDeleteTrustedCA();
  const [addOpen, setAddOpen] = useState(false);
  const [deleting, setDeleting] = useState<{ id: number; name: string } | null>(null);
  const [viewing, setViewing] = useState<TrustedCADetailOut | null>(null);
  const [editingSetting, setEditingSetting] = useState<SettingOut | null>(null);
  const [editValue, setEditValue] = useState("");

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
              const detail = await getTrustedCA(row.id);
              setViewing(detail);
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

  const settingActionsCol: Column<SettingRow> = {
    key: "actions",
    header: "",
    render: (row) => (
      <Button
        variant="ghost"
        size="icon"
        aria-label={`Edit ${row.key}`}
        title="Edit setting"
        onClick={() => {
          setEditingSetting({
            key: row.key,
            value: row.value,
            created_at: "",
            updated_at: "",
          });
          setEditValue(row.value);
        }}
      >
        <SettingsIcon className="h-4 w-4" aria-hidden="true" />
      </Button>
    ),
  };

  const settingColumns: Column<SettingRow>[] = [
    { key: "key", header: "Key", render: (row) => <code className="text-sm">{row.key}</code> },
    {
      key: "description",
      header: "Description",
      render: (row) => <span className="text-sm text-fg-muted">{row.description}</span>,
    },
    {
      key: "value",
      header: "Value",
      render: (row) => <code className="text-sm text-fg-muted">{row.value}</code>,
    },
    settingActionsCol,
  ];

  return (
    <div className="mx-auto flex max-w-4xl flex-col gap-6">
      <PageHeader title="Settings" description="System-wide configuration" />

      <Card>
        <CardHeader
          title="Runtime Settings"
          description="Settings that affect gateway behavior at runtime. Changes take effect immediately without restart."
        />
        <CardBody>
          {settings.isError ? (
            <LoadError label="runtime settings" error={settings.error} onRetry={() => settings.refetch()} />
          ) : (
            <DataTable
              rows={settings.data?.map((s) => ({
                key: s.key,
                value: s.value,
                description: SETTING_DESCRIPTIONS[s.key] ?? "No description",
              })) ?? []}
              columns={settingColumns}
              rowKey={(r) => r.key}
              loading={settings.isLoading}
              caption="Runtime settings"
              emptyState={
                <EmptyState icon={<SettingsIcon className="h-8 w-8" />} title="No runtime settings available" />
              }
            />
          )}
        </CardBody>
      </Card>

      <Card>
        <CardHeader
          title="Trusted CA Certificates"
          description="Custom CA certificates used for TLS verification (e.g. Keycloak with self-signed certs). The gateway uses these when fetching JWKS from OAuth 2.0 authorization servers."
          actions={
            <Button size="sm" onClick={() => setAddOpen(true)}>
              <Plus className="mr-1.5 h-3.5 w-3.5" aria-hidden="true" />
              Add CA
            </Button>
          }
        />
        <CardBody>
          {cas.isError ? (
            <LoadError label="trusted CA certificates" error={cas.error} onRetry={() => cas.refetch()} />
          ) : (
            <DataTable
              rows={cas.data ?? []}
              columns={[...columns, actionsCol]}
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

      {addOpen && (
        <AddCADialog
          open={addOpen}
          onOpenChange={setAddOpen}
          onSuccess={() => {
            cas.refetch();
            setAddOpen(false);
          }}
        />
      )}

      <DeleteDialog
        target={deleting}
        onClose={() => setDeleting(null)}
        mutation={deleteCA}
        title="Delete CA certificate?"
        description={(ca) =>
          `Remove "${ca.name}" from trusted CAs. Future TLS connections to authorization servers using this CA will fail.`
        }
        successMessage="CA deleted"
      />

      {viewing && (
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
      )}

      {editingSetting && (
        <EditSettingDialog
          open={!!editingSetting}
          onOpenChange={() => setEditingSetting(null)}
          setting={editingSetting}
          value={editValue}
          onValueChange={setEditValue}
          onSubmit={async () => {
            try {
              await updateSetting.mutateAsync({
                key: editingSetting.key,
                body: { value: editValue },
              });
              toast("success", "Setting updated");
              setEditingSetting(null);
              settings.refetch();
            } catch (err) {
              toast("error", "Failed to update setting", errorDetail(err));
            }
          }}
          loading={updateSetting.isPending}
        />
      )}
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

  const handleFile = async (e: React.ChangeEvent<HTMLInputElement>) => {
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
          handleSubmit();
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
            onChange={handleFile}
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

function EditSettingDialog({
  open,
  onOpenChange,
  setting,
  value,
  onValueChange,
  onSubmit,
  loading,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  setting: SettingOut | null;
  value: string;
  onValueChange: (value: string) => void;
  onSubmit: () => void;
  loading: boolean;
}) {
  if (!setting) return null;

  const description = SETTING_DESCRIPTIONS[setting.key] ?? "No description";

  return (
    <Dialog open={open} onOpenChange={onOpenChange} title={`Edit ${setting.key}`}>
      <form
        className="flex flex-col gap-4"
        onSubmit={(e) => {
          e.preventDefault();
          onSubmit();
        }}
      >
        <div>
          <p className="text-xs font-medium text-fg-muted">Description</p>
          <p className="text-sm text-fg-muted">{description}</p>
        </div>

        <Field label="Value" htmlFor="setting-value">
          <Input
            id="setting-value"
            value={value}
            onChange={(e) => onValueChange(e.target.value)}
            required
          />
        </Field>

        <div className="flex justify-end gap-2">
          <Button variant="secondary" type="button" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button type="submit" loading={loading} disabled={!value}>
            <Save className="mr-1.5 h-3.5 w-3.5" aria-hidden="true" />
            Save
          </Button>
        </div>
      </form>
    </Dialog>
  );
}