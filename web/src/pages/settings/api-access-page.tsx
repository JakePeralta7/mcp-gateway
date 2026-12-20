import { PageLayout } from "@ui/layout/PageLayout";
import { Button } from "@ui/ui/Button";
import { Card, CardBody, CardHeader } from "@ui/ui/Card";
import { ConfirmDialog } from "@ui/ui/ConfirmDialog";
import { Dialog } from "@ui/ui/Dialog";
import { EmptyState } from "@ui/ui/EmptyState";
import { ApiErrorView } from "@ui/ui/ErrorState";
import { Field, Input } from "@ui/ui/FormField";
import { LoadingSpinner } from "@ui/ui/LoadingSpinner";
import { Copy, KeyRound, Plus, RefreshCw, Trash2 } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import {
  useApiTokens,
  useCreateApiToken,
  useRevokeApiToken,
  useRotateApiToken,
} from "../../api/hooks";
import type { ApiTokenOut } from "../../api/types";
import { errorDetail } from "../../lib/utils";

const DEFAULT_EXPIRY_DAYS = 90;
const MAX_EXPIRY_DAYS = 365;

interface RevealedToken {
  name: string;
  prefix: string;
  token: string;
}

function tokenStatus(token: ApiTokenOut): "revoked" | "expired" | "active" {
  if (token.revoked_at) return "revoked";
  if (new Date(token.expires_at).getTime() <= Date.now()) return "expired";
  return "active";
}

function formatDate(value: string | null): string {
  return value ? new Date(value).toLocaleString() : "Never";
}

/** Session-only API token management: create (one-time reveal), list, revoke, rotate. */
export function ApiAccessPage() {
  const tokens = useApiTokens();
  const [creating, setCreating] = useState(false);
  const [revealed, setRevealed] = useState<RevealedToken | null>(null);
  const [revoking, setRevoking] = useState<ApiTokenOut | null>(null);
  const [rotating, setRotating] = useState<ApiTokenOut | null>(null);
  const revoke = useRevokeApiToken();
  const rotate = useRotateApiToken();

  const rows = tokens.data ?? [];

  return (
    <PageLayout
      title="API access"
      subtitle="Bearer tokens for the versioned public API (/api/v1). Tokens are not agent keys and can never manage tokens or reach settings, secrets or the auth lifecycle."
      actions={
        <Button onClick={() => setCreating(true)}>
          <Plus className="mr-1.5 h-4 w-4" aria-hidden="true" />
          Create token
        </Button>
      }
    >
      <Card>
        <CardHeader>
          <h2 className="text-sm font-semibold text-fg">Your tokens</h2>
          <p className="text-xs text-fg-muted">
            Scopes are read/write (write implies read). Expiry is required: 90 days by default, at
            most 365.
          </p>
        </CardHeader>
        <CardBody>
          {tokens.isError ? (
            <ApiErrorView
              error={tokens.error}
              title="Could not load API tokens"
              onRetry={() => void tokens.refetch()}
            />
          ) : tokens.isLoading ? (
            <LoadingSpinner />
          ) : rows.length === 0 ? (
            <EmptyState
              icon={<KeyRound className="h-8 w-8" />}
              title="No API tokens yet"
              description="Create one to let a script or client call the gateway API as you."
            />
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <caption className="sr-only">Your API tokens</caption>
                <thead>
                  <tr className="border-b border-border text-left text-xs uppercase tracking-wide text-fg-muted">
                    <th scope="col" className="py-2 pr-3 font-medium">
                      Name
                    </th>
                    <th scope="col" className="py-2 pr-3 font-medium">
                      Prefix
                    </th>
                    <th scope="col" className="py-2 pr-3 font-medium">
                      Scopes
                    </th>
                    <th scope="col" className="py-2 pr-3 font-medium">
                      Expires
                    </th>
                    <th scope="col" className="py-2 pr-3 font-medium">
                      Last used
                    </th>
                    <th scope="col" className="py-2 pr-3 font-medium">
                      Status
                    </th>
                    <th scope="col" className="py-2 font-medium">
                      <span className="sr-only">Actions</span>
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((token) => {
                    const status = tokenStatus(token);
                    return (
                      <tr key={token.id} className="border-b border-border last:border-0">
                        <td className="py-3 pr-3 text-fg">{token.name}</td>
                        <td className="py-3 pr-3">
                          <code className="text-xs text-fg-muted">{token.prefix}…</code>
                        </td>
                        <td className="py-3 pr-3 text-fg-muted">{token.scopes.join(", ")}</td>
                        <td className="py-3 pr-3 text-fg-muted">
                          {formatDate(token.expires_at)}
                          {token.rotation_due && status === "active" ? (
                            <span className="ml-2 rounded-full bg-warning-100 px-2 py-0.5 text-caption text-warning-800">
                              rotate ({(token.rotation_reasons ?? []).join(", ")})
                            </span>
                          ) : null}
                        </td>
                        <td className="py-3 pr-3 text-fg-muted">
                          {formatDate(token.last_used_at)}
                        </td>
                        <td className="py-3 pr-3">
                          <span
                            className={
                              status === "active"
                                ? "rounded-full bg-success-100 px-2 py-0.5 text-caption text-success-800"
                                : "rounded-full bg-bg-muted px-2 py-0.5 text-caption text-fg-muted"
                            }
                          >
                            {status}
                          </span>
                        </td>
                        <td className="py-3">
                          {status === "active" ? (
                            <div className="flex items-center justify-end gap-1">
                              <Button
                                variant="ghost"
                                size="icon"
                                aria-label={`Rotate ${token.name}`}
                                title="Rotate token"
                                onClick={() => setRotating(token)}
                              >
                                <RefreshCw className="h-4 w-4" aria-hidden="true" />
                              </Button>
                              <Button
                                variant="ghost"
                                size="icon"
                                aria-label={`Revoke ${token.name}`}
                                title="Revoke token"
                                onClick={() => setRevoking(token)}
                              >
                                <Trash2 className="h-4 w-4 text-danger-500" aria-hidden="true" />
                              </Button>
                            </div>
                          ) : null}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </CardBody>
      </Card>

      {creating ? (
        <CreateTokenDialog
          onClose={() => setCreating(false)}
          onCreated={(value) => {
            setCreating(false);
            setRevealed(value);
          }}
        />
      ) : null}

      {revealed ? <RevealTokenDialog value={revealed} onClose={() => setRevealed(null)} /> : null}

      <ConfirmDialog
        open={revoking !== null}
        onOpenChange={(open) => !open && setRevoking(null)}
        title={`Revoke ${revoking?.name ?? "token"}?`}
        description="Revocation is immediate: any client using this token stops working. This cannot be undone."
        confirmLabel="Revoke token"
        loading={revoke.isPending}
        onConfirm={() => {
          if (!revoking) return;
          void revoke
            .mutateAsync(revoking.id)
            .then(() => {
              setRevoking(null);
              toast.success("Token revoked");
            })
            .catch((err) =>
              toast.error("Failed to revoke token", { description: errorDetail(err) }),
            );
        }}
      />

      <ConfirmDialog
        open={rotating !== null}
        onOpenChange={(open) => !open && setRotating(null)}
        title={`Rotate ${rotating?.name ?? "token"}?`}
        description="The old token is revoked immediately and a new one is shown once. Update every client that uses it."
        confirmLabel="Rotate token"
        loading={rotate.isPending}
        onConfirm={() => {
          if (!rotating) return;
          void rotate
            .mutateAsync(rotating.id)
            .then((created) => {
              setRotating(null);
              setRevealed({
                name: created.name,
                prefix: created.prefix,
                token: created.token,
              });
            })
            .catch((err) =>
              toast.error("Failed to rotate token", { description: errorDetail(err) }),
            );
        }}
      />
    </PageLayout>
  );
}

function CreateTokenDialog({
  onClose,
  onCreated,
}: {
  onClose: () => void;
  onCreated: (value: RevealedToken) => void;
}) {
  const create = useCreateApiToken();
  const [name, setName] = useState("");
  const [readScope, setReadScope] = useState(true);
  const [writeScope, setWriteScope] = useState(false);
  const [expiryDays, setExpiryDays] = useState(String(DEFAULT_EXPIRY_DAYS));
  const [error, setError] = useState<string | null>(null);

  const submit = () => {
    setError(null);
    const days = Number(expiryDays);
    if (!name.trim()) {
      setError("Name is required.");
      return;
    }
    if (!readScope && !writeScope) {
      setError("At least one scope is required.");
      return;
    }
    if (!Number.isInteger(days) || days < 1 || days > MAX_EXPIRY_DAYS) {
      setError(`Expiry must be 1-${MAX_EXPIRY_DAYS} days.`);
      return;
    }
    const scopes = [...(readScope || writeScope ? ["read"] : []), ...(writeScope ? ["write"] : [])];
    void create
      .mutateAsync({
        name: name.trim(),
        scopes,
        expires_at: new Date(Date.now() + days * 86_400_000).toISOString(),
      })
      .then((created) =>
        onCreated({ name: created.name, prefix: created.prefix, token: created.token }),
      )
      .catch((err) => setError(errorDetail(err)));
  };

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()} title="Create API token">
      <div className="flex flex-col gap-4">
        <Field label="Name" htmlFor="token-name">
          <Input
            id="token-name"
            value={name}
            onChange={(event) => setName(event.target.value)}
            placeholder="e.g. ci-deploy"
            autoComplete="off"
          />
        </Field>
        <fieldset className="flex flex-col gap-2">
          <legend className="text-sm font-medium text-fg">Scopes</legend>
          <label className="flex items-center gap-2 text-sm text-fg">
            <input
              type="checkbox"
              checked={readScope || writeScope}
              disabled={writeScope}
              onChange={(event) => setReadScope(event.target.checked)}
            />
            read (implied by write)
          </label>
          <label className="flex items-center gap-2 text-sm text-fg">
            <input
              type="checkbox"
              checked={writeScope}
              onChange={(event) => setWriteScope(event.target.checked)}
            />
            write
          </label>
        </fieldset>
        <Field label="Expires in (days)" htmlFor="token-expiry">
          <Input
            id="token-expiry"
            type="number"
            min={1}
            max={MAX_EXPIRY_DAYS}
            value={expiryDays}
            onChange={(event) => setExpiryDays(event.target.value)}
          />
        </Field>
        {error ? (
          <p className="text-xs text-danger-700" role="alert">
            {error}
          </p>
        ) : null}
        <div className="flex justify-end gap-2">
          <Button variant="secondary" onClick={onClose}>
            Cancel
          </Button>
          <Button onClick={submit} loading={create.isPending}>
            Create token
          </Button>
        </div>
      </div>
    </Dialog>
  );
}

function RevealTokenDialog({ value, onClose }: { value: RevealedToken; onClose: () => void }) {
  const copy = () => {
    void navigator.clipboard
      .writeText(value.token)
      .then(() => toast.success("Token copied"))
      .catch(() => toast.error("Could not copy the token"));
  };

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()} title={`Token for ${value.name}`}>
      <div className="flex flex-col gap-4">
        <p className="text-sm text-fg-muted">
          This is the only time the token is shown. Copy it now and store it securely; closing this
          dialog loses it and you will have to rotate the token.
        </p>
        <div className="flex items-center gap-2">
          <code className="min-w-0 flex-1 overflow-x-auto rounded-lg bg-bg-muted p-3 text-xs text-fg">
            {value.token}
          </code>
          <Button variant="secondary" size="icon" aria-label="Copy token" onClick={copy}>
            <Copy className="h-4 w-4" aria-hidden="true" />
          </Button>
        </div>
        <p className="text-xs text-fg-muted">
          Send it as <code>Authorization: Bearer &lt;token&gt;</code> to
          <code> /api/v1</code>. Prefix for identification: <code>{value.prefix}…</code>.
        </p>
        <div className="flex justify-end">
          <Button onClick={onClose}>I copied it</Button>
        </div>
      </div>
    </Dialog>
  );
}
