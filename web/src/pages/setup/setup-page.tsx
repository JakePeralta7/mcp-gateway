import { useQueryClient } from "@tanstack/react-query";
import { Navigate, useNavigate } from "@tanstack/react-router";
import { CompletionPanel } from "@ui/layout/CompletionPanel";
import { ErrorSummary, type ErrorSummaryItem } from "@ui/layout/ErrorSummary";
import { FirstRunShell } from "@ui/layout/FirstRunShell";
import { SetupStep } from "@ui/layout/SetupStep";
import { SetupWizard, type SetupWizardStep } from "@ui/layout/SetupWizard";
import { ApiErrorView, ConflictPanel } from "@ui/ui/ErrorState";
import { Field, Input } from "@ui/ui/FormField";
import { LoadingSpinner } from "@ui/ui/LoadingSpinner";
import { RevisionBadge } from "@ui/ui/StatusBadge";
import { type ReactNode, useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { ApiError } from "../../api/client";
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
import { errorDetail, formatApiError, isConflict, isNotFound } from "../../lib/utils";

type Step = 0 | 1 | 2;

const WIZARD_STEPS: SetupWizardStep[] = [
  { id: "admin", label: "Admin account" },
  { id: "config", label: "Configuration" },
  { id: "finish", label: "Finish" },
];

const STEP_IDS = ["admin", "config", "finish"] as const;

const TOKEN_HINT =
  "Copy the setup_token= value from the server logs (docker compose logs app | grep setup_token=).";
const TOKEN_INVALID_MESSAGE =
  "That setup token isn't valid. Check the server logs for the setup_token= line and try again. " +
  "If it was invalidated after too many failed attempts, restart the gateway to mint a new one.";
const PASSWORD_POLICY_MESSAGE =
  "Password must be at least 15 characters and must not be a common or blocklisted password.";
const MIN_PASSWORD_LENGTH = 15;

/**
 * True when a 422 reports a password-policy failure. The canonical envelope
 * names the field in `errors`/`fields` (`body.password`); legacy FastAPI
 * bodies carry it in the loc list or a fields map. Message text is the last
 * resort, matching the old detail-string behavior.
 */
function isPasswordPolicyError(err: unknown): boolean {
  if (!(err instanceof ApiError) || err.status !== 422) return false;
  const mentionsPassword = (value: unknown): boolean =>
    typeof value === "string" && value.toLowerCase().includes("password");

  if (err.errors.some((item) => mentionsPassword(item.field) || mentionsPassword(item.detail))) {
    return true;
  }
  if (Object.keys(err.fields).some(mentionsPassword)) return true;

  const body = err.body;
  if (typeof body === "string") return mentionsPassword(body);
  if (typeof body !== "object" || body === null) return false;
  const record = body as Record<string, unknown>;
  if (mentionsPassword(record.message) || mentionsPassword(record.title)) return true;
  const detail = record.detail;
  if (Array.isArray(detail)) {
    return detail.some((item) => {
      if (typeof item !== "object" || item === null) return mentionsPassword(item);
      const entry = item as { loc?: unknown; msg?: unknown };
      return (
        (Array.isArray(entry.loc) && entry.loc.some(mentionsPassword)) ||
        mentionsPassword(entry.msg)
      );
    });
  }
  if (mentionsPassword(detail)) return true;
  const fields = record.fields;
  return typeof fields === "object" && fields !== null
    ? Object.keys(fields).some(mentionsPassword)
    : false;
}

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

function fieldMessage(errors: ErrorSummaryItem[], fieldId: string): string | undefined {
  return errors.find((error) => error.fieldId === fieldId)?.message;
}

/**
 * Shared first-run shell for every setup branch. The error summary is always
 * mounted (error-free at first) so its empty-to-non-empty transition on a
 * failed submit moves focus to the summary; conditionally rendering it
 * would mount it with errors present and suppress that focus.
 */
function SetupShell({
  title,
  errors,
  footerMeta,
  children,
}: {
  title: string;
  errors: ErrorSummaryItem[];
  footerMeta?: ReactNode;
  children: ReactNode;
}) {
  useEffect(() => {
    const previousTitle = document.title;
    document.title = title;
    return () => {
      document.title = previousTitle;
    };
  }, [title]);

  return (
    <FirstRunShell
      appName="mcp-gateway"
      title={title}
      footerMeta={footerMeta}
      errorRegion={<ErrorSummary errors={errors} documentTitle={title} />}
    >
      {children}
    </FirstRunShell>
  );
}

export function SetupPage() {
  const navigate = useNavigate();
  const client = useQueryClient();
  const [reviewStep, setReviewStep] = useState<Step | null>(null);
  const [revision, setRevision] = useState<number | null>(null);
  const status = useSetupStatus();
  const bootstrapStatus = useBootstrapStatus();
  const me = useMe();

  // Step 1: first admin account.
  const bootstrap = useBootstrap();
  const [setupToken, setSetupToken] = useState("");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [adminErrors, setAdminErrors] = useState<ErrorSummaryItem[]>([]);

  // Step 2: required configuration.
  const update = useUpdateConfig();
  const setSecret = useSetConfigSecret();
  const [draft, setDraft] = useState<Record<string, unknown>>({});
  const [secretDraft, setSecretDraft] = useState<Record<string, string>>({});
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [configError, setConfigError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [initialised, setInitialised] = useState(false);

  // Step 3: finish.
  const complete = useCompleteSetup();
  const [finishErrors, setFinishErrors] = useState<ErrorSummaryItem[]>([]);

  const seedFrom = useCallback((data: ConfigListOut) => {
    const next: Record<string, unknown> = {};
    for (const entry of data.entries) {
      if (!entry.secret) next[entry.key] = entry.value;
    }
    setDraft(next);
    setSecretDraft({});
    setFieldErrors({});
    setInitialised(true);
  }, []);

  // The authoritative wizard step comes from the server, so a refresh after the
  // admin was created resumes at configuration instead of dead-ending.
  const needsAdmin = status.data?.needs_admin ?? true;
  const completed = status.data?.setup_completed ?? false;

  // /setup is an auth page, but the config steps need an admin session. If the
  // admin was created elsewhere and this browser is signed out, send the user
  // to /login instead of rendering a form that would just 401.
  const signedOutResume =
    status.data != null && !needsAdmin && !completed && !me.isLoading && me.data == null;

  const configEnabled =
    status.data != null && !signedOutResume && !completed && (reviewStep !== null || !needsAdmin);
  const config = useConfig({ enabled: configEnabled });

  useEffect(() => {
    if (!config.data || initialised) return;
    seedFrom(config.data);
  }, [config.data, initialised, seedFrom]);

  if (status.isLoading) return <LoadingSpinner fullPage />;

  if (status.isError) {
    return (
      <SetupShell title="Set up mcp-gateway" errors={[]}>
        <ApiErrorView
          error={status.error}
          title="Could not check setup status"
          onRetry={() => void status.refetch()}
        />
      </SetupShell>
    );
  }

  if (signedOutResume) {
    return <Navigate to="/login" replace />;
  }

  const step: Step = reviewStep ?? (needsAdmin ? 0 : completed ? 2 : 1);

  // Token is required while bootstrap is pending (token_required is true iff
  // needs_bootstrap); default to showing the field until the status resolves.
  const tokenRequired = bootstrapStatus.data?.token_required ?? true;

  const visibleNonSecrets = wizardEntries(config.data, draft, false);
  const visibleSecrets = wizardEntries(config.data, draft, true);

  const configErrors: ErrorSummaryItem[] = configError
    ? [{ message: configError }]
    : Object.entries(fieldErrors)
        .filter(([, message]) => Boolean(message))
        .map(([key, message]) => ({ fieldId: `config-${key}`, message }));

  const stepErrors = [adminErrors, configErrors, finishErrors];
  const steps: SetupWizardStep[] = WIZARD_STEPS.map((wizardStep, index) =>
    index === step
      ? { ...wizardStep, status: stepErrors[index].length > 0 ? "error" : undefined }
      : wizardStep,
  );

  // Each step's submit handler is wired to both its <form onSubmit> (Enter
  // submission) and the wizard primary button (always type="button"); the
  // shared handler calls preventDefault so neither path double-submits.
  const submitAdmin = async (event?: React.FormEvent) => {
    event?.preventDefault();
    const validation: ErrorSummaryItem[] = [];
    if (username.trim().length < 2) {
      validation.push({
        fieldId: "setup-username",
        message: "Username must be at least 2 characters.",
      });
    } else if (/\s/.test(username)) {
      validation.push({
        fieldId: "setup-username",
        message: "Username must not contain spaces.",
      });
    }
    if (tokenRequired && !setupToken.trim()) {
      validation.push({ fieldId: "setup-token", message: "Setup token is required." });
    }
    if (password.length < MIN_PASSWORD_LENGTH) {
      validation.push({
        fieldId: "setup-password",
        message: `Password must be at least ${MIN_PASSWORD_LENGTH} characters.`,
      });
    } else if (password !== confirm) {
      validation.push({ fieldId: "setup-confirm", message: "Passwords do not match." });
    }
    setAdminErrors(validation);
    if (validation.length > 0) return;
    try {
      await bootstrap.mutateAsync({
        username: username.trim(),
        password,
        setup_token: tokenRequired ? setupToken.trim() : undefined,
      });
      toast.success("Admin account created");
      // Bootstrap issues an admin session, so the next step can save config.
      setReviewStep(1);
    } catch (err) {
      if (isConflict(err) || isNotFound(err) || errorDetail(err).includes("already_bootstrapped")) {
        // Another replica (or a refreshed tab) created the admin first.
        await Promise.all([status.refetch(), bootstrapStatus.refetch()]);
        setReviewStep(1);
        return;
      }
      if (errorDetail(err).includes("invalid_setup_token")) {
        setAdminErrors(
          tokenRequired
            ? [{ fieldId: "setup-token", message: TOKEN_INVALID_MESSAGE }]
            : [{ message: TOKEN_INVALID_MESSAGE }],
        );
      } else if (isPasswordPolicyError(err)) {
        setAdminErrors([{ fieldId: "setup-password", message: PASSWORD_POLICY_MESSAGE }]);
      } else {
        setAdminErrors([{ message: formatApiError(err).message }]);
      }
    }
  };

  // Each phase commits independently, so a later conflict leaves earlier
  // writes in place. Report exactly what was applied instead of pretending
  // everything was discarded.
  const reseedAfterConflict = async (applied: string[]) => {
    const fresh = await config.refetch();
    if (fresh.data) {
      seedFrom(fresh.data);
      setRevision(fresh.data.revision);
    }
    setNotice(
      applied.length === 0
        ? "Server values loaded; your unsaved changes were discarded."
        : `Saved before the conflict: ${applied.join(", ")}. Later changes were not applied; the latest server values are loaded.`,
    );
    setConfigError(null);
  };

  const submitConfig = async (event?: React.FormEvent) => {
    event?.preventDefault();
    setConfigError(null);
    setNotice(null);
    const currentRevision = revision ?? config.data?.revision;
    if (currentRevision == null) return;

    const errors: Record<string, string> = {};
    for (const entry of visibleNonSecrets) {
      const message = validateConfigValue(entry, draft[entry.key]);
      if (message) errors[entry.key] = message;
    }
    setFieldErrors(errors);
    if (Object.keys(errors).length > 0) return;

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
      setRevision(nextRevision);
      setReviewStep(2);
    } catch (err) {
      if (isConflict(err) || isNotFound(err)) {
        await reseedAfterConflict(applied);
      } else {
        setConfigError(formatApiError(err).message);
      }
    }
  };

  const submitFinish = async (event?: React.FormEvent) => {
    event?.preventDefault();
    setFinishErrors([]);
    try {
      await complete.mutateAsync({ expected_revision: revision ?? 0 });
      toast.success("Setup complete");
      client.invalidateQueries({ queryKey: QUERY_KEYS.setupStatus });
      navigate({ to: "/" });
    } catch (err) {
      if (isConflict(err) || isNotFound(err)) {
        const fresh = await config.refetch();
        setRevision(fresh.data?.revision ?? revision ?? 0);
        if (fresh.data) seedFrom(fresh.data);
        setConfigError("Setup state changed elsewhere. Review the latest values and finish again.");
        setReviewStep(1);
      } else {
        setFinishErrors([{ message: formatApiError(err).message }]);
      }
    }
  };

  if (completed && reviewStep === null) {
    return <SetupComplete />;
  }

  const onContinue =
    step === 0
      ? () => void submitAdmin()
      : step === 1
        ? () => void submitConfig()
        : () => void submitFinish();

  const primaryAction =
    step === 0
      ? {
          label: "Create admin account",
          busy: bootstrap.isPending,
          busyLabel: "Creating admin account…",
        }
      : step === 1
        ? {
            label: "Save and continue",
            busy: update.isPending || setSecret.isPending,
            busyLabel: "Saving…",
          }
        : {
            label: "Finish setup",
            busy: complete.isPending,
            busyLabel: "Finishing setup…",
          };

  return (
    <SetupShell
      title="Set up mcp-gateway"
      errors={stepErrors[step]}
      footerMeta={<span>First access is protected by a single-use setup token.</span>}
    >
      <SetupWizard
        steps={steps}
        currentStepId={STEP_IDS[step]}
        onContinue={onContinue}
        primaryAction={primaryAction}
      >
        {step === 0 ? (
          <form onSubmit={(event) => void submitAdmin(event)} noValidate>
            <SetupStep heading="Create admin account">
              <div className="flex flex-col gap-4">
                <Field
                  label="Username"
                  htmlFor="setup-username"
                  error={fieldMessage(adminErrors, "setup-username")}
                >
                  <Input
                    id="setup-username"
                    value={username}
                    onChange={(event) => setUsername(event.target.value)}
                    autoComplete="username"
                    placeholder="admin"
                    autoFocus
                  />
                </Field>
                <Field
                  label="Password"
                  htmlFor="setup-password"
                  hint={`At least ${MIN_PASSWORD_LENGTH} characters`}
                  error={fieldMessage(adminErrors, "setup-password")}
                >
                  <Input
                    id="setup-password"
                    type="password"
                    value={password}
                    onChange={(event) => setPassword(event.target.value)}
                    autoComplete="new-password"
                  />
                </Field>
                <Field
                  label="Confirm password"
                  htmlFor="setup-confirm"
                  error={fieldMessage(adminErrors, "setup-confirm")}
                >
                  <Input
                    id="setup-confirm"
                    type="password"
                    value={confirm}
                    onChange={(event) => setConfirm(event.target.value)}
                    autoComplete="new-password"
                  />
                </Field>
                {tokenRequired ? (
                  <Field
                    label="Setup token"
                    htmlFor="setup-token"
                    hint={TOKEN_HINT}
                    error={fieldMessage(adminErrors, "setup-token")}
                  >
                    <Input
                      id="setup-token"
                      type="password"
                      value={setupToken}
                      onChange={(event) => setSetupToken(event.target.value)}
                      autoComplete="off"
                    />
                  </Field>
                ) : null}
              </div>
            </SetupStep>
          </form>
        ) : step === 1 ? (
          <form onSubmit={(event) => void submitConfig(event)} noValidate>
            <SetupStep
              heading="Configure the gateway"
              intro="Choose how agents authenticate and where audit logs are written. You can change every value later in Settings."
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
                  <div className="flex justify-end">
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
                        placeholder={
                          entry.configured ? "Leave blank to keep current value" : "Not set"
                        }
                        onChange={(event) =>
                          setSecretDraft((prev) => ({ ...prev, [entry.key]: event.target.value }))
                        }
                      />
                    </Field>
                  ))}
                </div>
              )}
            </SetupStep>
          </form>
        ) : (
          <form onSubmit={(event) => void submitFinish(event)} noValidate>
            <SetupStep
              heading="Ready to go"
              intro="Configuration is stored in Postgres. Changes that need a process restart are marked in Settings; everything else applies immediately across replicas."
            >
              <RevisionBadge revision={revision} />
            </SetupStep>
          </form>
        )}
      </SetupWizard>
    </SetupShell>
  );
}

function SetupComplete() {
  const navigate = useNavigate();
  const headingRef = useRef<HTMLHeadingElement>(null);

  useEffect(() => {
    headingRef.current?.focus();
  }, []);

  return (
    <SetupShell title="Setup complete" errors={[]}>
      <CompletionPanel
        ref={headingRef}
        title="mcp-gateway is ready"
        description="First-run setup is already finished. Continue to the dashboard or change settings later."
        ctaLabel="Open mcp-gateway"
        onCta={() => navigate({ to: "/" })}
      />
    </SetupShell>
  );
}
