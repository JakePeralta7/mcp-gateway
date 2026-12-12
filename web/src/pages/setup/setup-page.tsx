import { useQueryClient } from "@tanstack/react-query";
import { Navigate, useNavigate } from "@tanstack/react-router";
import { Button } from "@ui/ui/Button";
import { ApiErrorView, ConflictPanel } from "@ui/ui/ErrorState";
import { Field, Input } from "@ui/ui/FormField";
import { LoadingSpinner } from "@ui/ui/LoadingSpinner";
import { RevisionBadge } from "@ui/ui/StatusBadge";
import { useEffect, useState } from "react";
import {
  QUERY_KEYS,
  useBootstrap,
  useBootstrapStatus,
  useCompleteSetup,
  useConfig,
  useMe,
  useSetConfigSecret,
  useSetupStatus,
  useUpdateConfig,
} from "../../api/hooks";
import type { ConfigEntryOut, ConfigListOut } from "../../api/types";
import { ConfigField, validateConfigValue } from "../../components/config/config-field";
import { AuthLayout } from "../../components/layout/auth-layout";
import { useToast } from "../../components/ui/toast";
import { errorDetail, formatApiError, isConflict, isNotFound } from "../../lib/utils";

type Step = 0 | 1 | 2;

/** Wizard fields come from backend metadata; no key lists live in the UI. */
function wizardEntries(
  data: ConfigListOut | undefined,
  draft: Record<string, unknown>,
  secret: boolean,
): ConfigEntryOut[] {
  if (!data) return [];
  const groupOrder = new Map(data.wizard_groups.map((group, index) => [group, index]));
  const visible = (entry: ConfigEntryOut) => {
    const when = entry.visible_when;
    return !when || String(draft[when.key] ?? "") === when.equals;
  };
  return data.entries
    .filter(
      (entry) =>
        entry.secret === secret &&
        Boolean(entry.wizard_group) &&
        !entry.ui_hidden &&
        visible(entry),
    )
    .sort((a, b) => {
      const groupDiff =
        (groupOrder.get(a.wizard_group ?? "") ?? 999) -
        (groupOrder.get(b.wizard_group ?? "") ?? 999);
      return groupDiff !== 0 ? groupDiff : a.order - b.order;
    });
}

export function SetupPage() {
  const [reviewStep, setReviewStep] = useState<Step | null>(null);
  const [revision, setRevision] = useState<number | null>(null);
  const status = useSetupStatus();
  const bootstrapStatus = useBootstrapStatus();
  const me = useMe();

  if (status.isLoading) return <LoadingSpinner fullPage />;

  if (status.isError) {
    return (
      <AuthLayout title="Set up mcp-gateway" subtitle="Checking setup status">
        <ApiErrorView
          error={status.error}
          title="Could not check setup status"
          onRetry={() => void status.refetch()}
        />
      </AuthLayout>
    );
  }

  // The authoritative wizard step comes from the server, so a refresh after the
  // admin was created resumes at configuration instead of dead-ending.
  const needsAdmin = status.data?.needs_admin ?? true;
  const completed = status.data?.setup_completed ?? false;

  // /setup is an auth page, but the config steps need an admin session. If the
  // admin was created elsewhere and this browser is signed out, send the user
  // to /login instead of rendering a form that would just 401.
  if (!needsAdmin && !completed && !me.isLoading && me.data == null) {
    return <Navigate to="/login" replace />;
  }

  const step: Step = reviewStep ?? (needsAdmin ? 0 : completed ? 2 : 1);

  const goToConfig = () => {
    setReviewStep(1);
  };

  const resumeAfterBootstrap = async () => {
    await Promise.all([status.refetch(), bootstrapStatus.refetch()]);
    goToConfig();
  };

  if (step === 0) {
    return (
      <AdminStep onCreated={goToConfig} onAlreadyBootstrapped={() => void resumeAfterBootstrap()} />
    );
  }

  if (step === 1) {
    return (
      <ConfigStep
        revision={revision}
        onRevisionChange={setRevision}
        onSaved={(nextRevision) => {
          setRevision(nextRevision);
          setReviewStep(2);
        }}
      />
    );
  }

  if (completed && reviewStep === null) {
    return <SetupComplete />;
  }

  return (
    <FinishStep
      revision={revision}
      onReview={(next) => {
        setRevision(next);
        setReviewStep(1);
      }}
    />
  );
}

function SetupComplete() {
  const navigate = useNavigate();
  return (
    <AuthLayout title="Setup complete" subtitle="mcp-gateway is ready">
      <div className="flex flex-col gap-4">
        <p className="text-sm text-fg-muted">
          First-run setup is already finished. Continue to the dashboard or change settings later.
        </p>
        <Button onClick={() => navigate({ to: "/" })}>Go to dashboard</Button>
      </div>
    </AuthLayout>
  );
}

function AdminStep({
  onCreated,
  onAlreadyBootstrapped,
}: {
  onCreated: () => void;
  onAlreadyBootstrapped: () => void;
}) {
  const { toast } = useToast();
  const bootstrap = useBootstrap();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [error, setError] = useState<string | null>(null);

  const onSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    if (username.trim().length < 2) {
      setError("Username must be at least 2 characters.");
      return;
    }
    if (/\s/.test(username)) {
      setError("Username must not contain spaces.");
      return;
    }
    if (password.length < 8) {
      setError("Password must be at least 8 characters.");
      return;
    }
    if (password !== confirm) {
      setError("Passwords do not match.");
      return;
    }
    try {
      await bootstrap.mutateAsync({ username: username.trim(), password });
      toast("success", "Admin account created");
      // Bootstrap issues an admin session, so the next step can save config.
      onCreated();
    } catch (err) {
      if (isConflict(err) || isNotFound(err) || errorDetail(err).includes("already_bootstrapped")) {
        // Another replica (or a refreshed tab) created the admin first.
        onAlreadyBootstrapped();
        return;
      }
      setError(formatApiError(err).message);
    }
  };

  return (
    <AuthLayout title="Set up mcp-gateway" subtitle="Step 1 of 3 – Create the first admin account">
      <form onSubmit={onSubmit} className="flex flex-col gap-4">
        <Field label="Username" htmlFor="setup-username">
          <Input
            id="setup-username"
            value={username}
            onChange={(e) => setUsername(e.target.value)}
            autoComplete="username"
            placeholder="admin"
            autoFocus
          />
        </Field>
        <Field label="Password" htmlFor="setup-password" hint="At least 8 characters">
          <Input
            id="setup-password"
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            autoComplete="new-password"
          />
        </Field>
        <Field label="Confirm password" htmlFor="setup-confirm">
          <Input
            id="setup-confirm"
            type="password"
            value={confirm}
            onChange={(e) => setConfirm(e.target.value)}
            autoComplete="new-password"
          />
        </Field>
        {error ? (
          <p className="text-xs text-danger-700" role="alert">
            {error}
          </p>
        ) : null}
        <Button type="submit" loading={bootstrap.isPending} className="mt-1">
          Create admin account
        </Button>
      </form>
    </AuthLayout>
  );
}

function ConfigStep({
  revision,
  onRevisionChange,
  onSaved,
}: {
  revision: number | null;
  onRevisionChange: (revision: number) => void;
  onSaved: (revision: number) => void;
}) {
  const config = useConfig();
  const update = useUpdateConfig();
  const setSecret = useSetConfigSecret();
  const [draft, setDraft] = useState<Record<string, unknown>>({});
  const [secretDraft, setSecretDraft] = useState<Record<string, string>>({});
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [initialised, setInitialised] = useState(false);

  const seedFrom = (data: ConfigListOut) => {
    const next: Record<string, unknown> = {};
    for (const entry of data.entries) {
      if (!entry.secret) next[entry.key] = entry.value;
    }
    setDraft(next);
    setSecretDraft({});
    setFieldErrors({});
    setInitialised(true);
  };

  useEffect(() => {
    if (!config.data || initialised) return;
    seedFrom(config.data);
  }, [config.data, initialised]);

  const visibleNonSecrets = wizardEntries(config.data, draft, false);
  const visibleSecrets = wizardEntries(config.data, draft, true);

  // Each phase commits independently, so a later conflict leaves earlier
  // writes in place. Report exactly what was applied instead of pretending
  // everything was discarded.
  const reseedAfterConflict = async (applied: string[]) => {
    const fresh = await config.refetch();
    if (fresh.data) {
      seedFrom(fresh.data);
      onRevisionChange(fresh.data.revision);
    }
    setNotice(
      applied.length === 0
        ? "Server values loaded; your unsaved changes were discarded."
        : `Saved before the conflict: ${applied.join(", ")}. Later changes were not applied; the latest server values are loaded.`,
    );
    setError(null);
  };

  const save = async () => {
    setError(null);
    setNotice(null);
    const currentRevision = revision ?? config.data?.revision;
    if (currentRevision == null) return;

    const errors: Record<string, string> = {};
    for (const entry of visibleNonSecrets) {
      const message = validateConfigValue(entry, draft[entry.key]);
      if (message) errors[entry.key] = message;
    }
    setFieldErrors(errors);
    if (Object.keys(errors).length > 0) {
      setError("Fix the highlighted fields before saving.");
      return;
    }

    const applied: string[] = [];
    try {
      const changes: Record<string, unknown> = {};
      for (const entry of visibleNonSecrets) changes[entry.key] = draft[entry.key];
      let nextRevision = (
        await update.mutateAsync({
          changes,
          expected_revision: currentRevision,
        })
      ).revision;
      applied.push("configuration values");

      for (const entry of visibleSecrets) {
        const value = secretDraft[entry.key] ?? "";
        if (!value) continue;
        nextRevision = (
          await setSecret.mutateAsync({
            key: entry.key,
            value,
            expectedRevision: nextRevision,
          })
        ).revision;
        applied.push(`secret ${entry.key}`);
      }
      onSaved(nextRevision);
    } catch (err) {
      if (isConflict(err) || isNotFound(err)) {
        await reseedAfterConflict(applied);
      } else {
        setError(formatApiError(err).message);
      }
    }
  };

  return (
    <AuthLayout
      title="Configure the gateway"
      subtitle="Step 2 of 3 – Stored in Postgres, editable later in Settings"
      wide
    >
      {config.isLoading ? (
        <LoadingSpinner />
      ) : config.isError ? (
        <ApiErrorView
          error={config.error}
          title="Could not load configuration"
          onRetry={() => void config.refetch()}
        />
      ) : (
        <div className="flex max-h-120 flex-col gap-3 overflow-y-auto">
          <div className="flex items-center justify-between gap-2">
            <p className="text-xs text-fg-muted">
              Choose how agents authenticate and where audit logs are written. You can change every
              value later in Settings.
            </p>
            <RevisionBadge revision={revision ?? config.data?.revision} />
          </div>
          {notice ? <ConflictPanel>{notice}</ConflictPanel> : null}
          {visibleNonSecrets.map((entry) => (
            <ConfigField
              key={entry.key}
              entry={entry}
              value={draft[entry.key]}
              error={fieldErrors[entry.key]}
              compact
              onChange={(value) => {
                setDraft((prev) => ({ ...prev, [entry.key]: value }));
                setFieldErrors((prev) => ({ ...prev, [entry.key]: "" }));
              }}
            />
          ))}
          <p className="mt-2 text-xs font-medium text-fg-muted">Secrets (write-only)</p>
          {visibleSecrets.map((entry) => (
            <Field
              key={entry.key}
              label={entry.label}
              htmlFor={`setup-secret-${entry.key}`}
              hint={entry.description}
            >
              <Input
                id={`setup-secret-${entry.key}`}
                type="password"
                value={secretDraft[entry.key] ?? ""}
                placeholder={entry.configured ? "Leave blank to keep current value" : "Not set"}
                onChange={(e) =>
                  setSecretDraft((prev) => ({ ...prev, [entry.key]: e.target.value }))
                }
              />
            </Field>
          ))}
          {error ? (
            <p className="text-xs text-danger-700" role="alert">
              {error}
            </p>
          ) : null}
          <Button onClick={save} loading={update.isPending || setSecret.isPending}>
            Save and continue
          </Button>
        </div>
      )}
    </AuthLayout>
  );
}

function FinishStep({
  revision,
  onReview,
}: {
  revision: number | null;
  onReview: (revision: number) => void;
}) {
  const navigate = useNavigate();
  const client = useQueryClient();
  const { toast } = useToast();
  const complete = useCompleteSetup();
  const config = useConfig();
  const [error, setError] = useState<string | null>(null);

  const finish = async () => {
    setError(null);
    try {
      await complete.mutateAsync({ expected_revision: revision ?? 0 });
      toast("success", "Setup complete");
      client.invalidateQueries({ queryKey: QUERY_KEYS.setupStatus });
      navigate({ to: "/" });
    } catch (err) {
      if (isConflict(err) || isNotFound(err)) {
        const fresh = await config.refetch();
        onReview(fresh.data?.revision ?? revision ?? 0);
        setError("Setup state changed elsewhere. Review the latest values and finish again.");
      } else {
        setError(formatApiError(err).message);
      }
    }
  };

  return (
    <AuthLayout title="Ready to go" subtitle="Step 3 of 3 – Finish first-run setup">
      <div className="flex flex-col gap-4">
        <p className="text-sm text-fg-muted">
          Configuration is stored in Postgres. Changes that need a process restart are marked in
          Settings; everything else applies immediately across replicas.
        </p>
        <RevisionBadge revision={revision} />
        {error ? (
          <p className="text-xs text-danger-700" role="alert">
            {error}
          </p>
        ) : null}
        <Button onClick={finish} loading={complete.isPending}>
          Finish setup
        </Button>
      </div>
    </AuthLayout>
  );
}
