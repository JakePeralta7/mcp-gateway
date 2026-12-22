import { Breadcrumbs } from "@ui/ui/Breadcrumbs";
import { Button } from "@ui/ui/Button";
import type { Column } from "@ui/ui/DataTable";
import { EmptyState } from "@ui/ui/EmptyState";
import { Eye, Plus, ShieldCheck, Trash2 } from "lucide-react";
import { getTrustedCA } from "../../api/endpoints";
import { useCreateTrustedCA, useDeleteTrustedCA, useTrustedCAs } from "../../api/hooks";
import type { TrustedCADetailOut, TrustedCAIn, TrustedCAOut } from "../../api/types";
import { MobileRecordCard } from "../../components/ui/mobile-record-card";
import { ResourceManagerPage } from "../../components/ui/resource-manager";

const caColumns: Column<TrustedCAOut>[] = [
  { id: "name", header: "Name", cell: (row) => row.name },
  {
    id: "fingerprint",
    header: "Fingerprint",
    cell: (row) => <code className="text-xs text-fg-muted">{row.fingerprint.slice(0, 16)}…</code>,
  },
  {
    id: "created_at",
    header: "Added",
    cell: (row) => new Date(row.created_at).toLocaleDateString(),
  },
];

const PEM_PLACEHOLDER = "-----BEGIN CERTIFICATE-----\n...\n-----END CERTIFICATE-----";

/** The page is policy only: the CRUD state machine lives in ResourceManagerPage. */
export function TrustedCAsPage() {
  return (
    <ResourceManagerPage<TrustedCAOut, TrustedCAIn, TrustedCADetailOut>
      descriptor={{
        page: {
          title: "Trusted CA Certificates",
          subtitle: "Custom certificate authorities used for TLS verification.",
          addLabel: "Add CA",
          addIcon: <Plus className="mr-1.5 h-3.5 w-3.5" aria-hidden="true" />,
          breadcrumbs: (
            <Breadcrumbs
              items={[{ label: "Settings", to: "/settings" }, { label: "Trusted CAs" }]}
            />
          ),
        },
        list: {
          useList: useTrustedCAs,
          columns: caColumns,
          keyExtractor: (row) => row.id,
          cardTitle: "Certificates",
          cardDescription: "CAs used when verifying TLS for OIDC providers and HTTP MCPs.",
          caption: "Trusted CA certificates",
          errorTitle: "Could not load trusted CAs",
          emptyState: (
            <EmptyState
              icon={<ShieldCheck className="h-8 w-8" />}
              title="No trusted CAs configured"
            />
          ),
          actions: (row, { view, remove }) => (
            <div className="flex items-center gap-1">
              <Button
                variant="ghost"
                size="icon"
                aria-label={`View ${row.name} certificate`}
                title="View certificate"
                onClick={() => view(row.id)}
              >
                <Eye className="h-4 w-4" aria-hidden="true" />
              </Button>
              <Button
                variant="ghost"
                size="icon"
                aria-label={`Delete ${row.name}`}
                title="Delete CA"
                onClick={() => remove(row)}
              >
                <Trash2 className="h-4 w-4 text-danger-500" aria-hidden="true" />
              </Button>
            </div>
          ),
          renderCard: (row, { view, remove }) => (
            <MobileRecordCard
              title={row.name}
              subtitle={
                <code className="text-xs text-fg-muted">{row.fingerprint.slice(0, 16)}…</code>
              }
              meta={[
                {
                  label: "Added",
                  value: new Date(row.created_at).toLocaleDateString(),
                },
              ]}
              actions={
                <>
                  <Button
                    variant="secondary"
                    size="sm"
                    aria-label={`View ${row.name} certificate`}
                    onClick={() => view(row.id)}
                  >
                    <Eye className="mr-1.5 h-4 w-4" aria-hidden="true" />
                    View
                  </Button>
                  <Button
                    variant="ghost"
                    size="sm"
                    aria-label={`Delete ${row.name}`}
                    onClick={() => remove(row)}
                  >
                    <Trash2 className="mr-1.5 h-4 w-4 text-danger-500" aria-hidden="true" />
                    Delete
                  </Button>
                </>
              }
            />
          ),
        },
        create: {
          useCreate: useCreateTrustedCA,
          dialogTitle: "Add Trusted CA",
          submitLabel: "Add CA",
          successToast: "CA added",
          failureToast: "Failed to add CA",
          fields: [
            {
              id: "name",
              label: "Name",
              placeholder: "e.g. Keycloak Self-Signed CA",
              required: true,
            },
            {
              id: "content",
              label: "Certificate (PEM)",
              kind: "textarea",
              className: "h-40 font-mono text-xs",
              placeholder: PEM_PLACEHOLDER,
              required: true,
            },
          ],
          fileUpload: {
            label: "Upload file",
            accept: ".pem,.crt,.cer",
            ariaLabel: "Upload CA certificate file",
            validate: (content) => content.includes("-----BEGIN CERTIFICATE-----"),
            invalidMessage: "Invalid file: file does not appear to be a PEM certificate",
            deriveName: (file, values) => values.name || file.name.replace(/\.(pem|crt|cer)$/i, ""),
          },
          toInput: (values) => ({ name: values.name ?? "", content: values.content ?? "" }),
        },
        remove: {
          useDelete: useDeleteTrustedCA,
          title: "Delete CA certificate?",
          description: (ca) =>
            `Remove "${ca.name}" from trusted CAs. Future TLS connections using this CA will fail.`,
          successMessage: "CA deleted",
          target: (row) => ({ id: row.id, name: row.name }),
        },
        detail: {
          fetch: getTrustedCA,
          title: (detail) => detail.name,
          loadingLabel: "Loading certificate…",
          description: "Certificate details",
          failureToast: "Failed to load CA",
          content: (detail) => (
            <div className="flex flex-col gap-3">
              <div>
                <p className="text-xs font-medium text-fg-muted">Fingerprint (SHA-256)</p>
                <code className="text-xs break-all text-fg">{detail.fingerprint}</code>
              </div>
              <div>
                <p className="text-xs font-medium text-fg-muted">Certificate Content</p>
                <pre className="mt-1 max-h-64 overflow-auto rounded-lg bg-bg-muted p-3 text-xs text-fg">
                  {detail.content}
                </pre>
              </div>
            </div>
          ),
        },
      }}
    />
  );
}
