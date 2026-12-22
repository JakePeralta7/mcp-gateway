import { Navigate, Outlet, useBlocker, useParams } from "@tanstack/react-router";
import { PageLayout } from "@ui/layout/PageLayout";
import { Alert } from "@ui/ui/Alert";
import { Button } from "@ui/ui/Button";
import { Card, CardBody, CardHeader } from "@ui/ui/Card";
import { ConfirmDialog } from "@ui/ui/ConfirmDialog";
import { Dialog } from "@ui/ui/Dialog";
import { EmptyState } from "@ui/ui/EmptyState";
import { ApiErrorView, ConflictPanel } from "@ui/ui/ErrorState";
import { Field, Input } from "@ui/ui/FormField";
import { LoadingSpinner } from "@ui/ui/LoadingSpinner";
import { RevisionBadge } from "@ui/ui/StatusBadge";
import { RotateCw, Settings as SettingsIcon } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import {
  useClearConfigSecret,
  useConfig,
  useReloadConfig,
  useSetConfigSecret,
  useUpdateConfig,
} from "../../api/hooks";
import type { ConfigEntryOut, ConfigListOut } from "../../api/types";
import {
  ConfigField,
  configValuesEqual,
  SecretConfigRow,
  validateConfigValue,
  valuesEqual,
} from "../../components/config/config-field";
import { useSettingsDraft } from "../../contexts/settings-draft-context";
import { canonicalSection, formatSectionLabel } from "../../lib/settings-sections";
import { errorDetail, formatApiError, isConflict, isNotFound } from "../../lib/utils";

/** Placeholder layout for the nested `/settings/*` routes. */
export function SettingsLayout() {
  return <Outlet />;
}

/** `/settings` redirects to the first section reported by the config registry. */
export function SettingsIndexRoute() {
  const config = useConfig();
  const first = config.data?.sections[0];

  if (config.isError) {
    return (
      <PageLayout title="Settings">
        <ApiErrorView
          error={config.error}
          title="Could not load configuration"
          onRetry={() => void config.refetch()}
        />
      </PageLayout>
    );
  }
  if (!first) return <LoadingSpinner fullPage />;
  return <Navigate to="/settings/$section" params={{ section: first }} replace />;
}

/** Path helper: another settings section keeps this route component mounted. */
function isSettingsSectionPath(pathname: string): boolean {
  return /^\/settings\/[^/]+$/.test(pathname) && pathname !== "/settings/trusted-cas";
}

export function SettingsPage() {
  const { reportDirtySections } = useSettingsDraft();
  const config = useConfig();
  const update = useUpdateConfig();
  const clearSecret = useClearConfigSecret();
  const reload = useReloadConfig();

  const [baseline, setBaseline] = useState<Record<string, unknown>>({});
  const [draft, setDraft] = useState<Record<string, unknown>>({});
  const [dirty, setDirty] = useState<Set<string>>(new Set());
  const [revision, setRevision] = useState<number>(0);
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [saveError, setSaveError] = useState<string | null>(null);
  const [conflictNotice, setConflictNotice] = useState<string | null>(null);
  const [restartNotice, setRestartNotice] = useState<string[]>([]);
  const [rotating, setRotating] = useState<ConfigEntryOut | null>(null);
  const [clearing, setClearing] = useState<ConfigEntryOut | null>(null);

  const seedFrom = (data: ConfigListOut) => {
    const values: Record<string, unknown> = {};
    for (const entry of data.entries) {
      if (!entry.secret && !entry.ui_hidden) values[entry.key] = entry.value;
    }
    setBaseline(values);
    setDraft(values);
    setRevision(data.revision);
    setFieldErrors({});
    setDirty(new Set());
    setSaveError(null);
  };

  // Seed the draft whenever fresh server data arrives and there are no unsaved
  // edits. This avoids clobbering a draft when a background refetch completes.
  const serverRevision = config.data?.revision;
  const seededRevision = useRef<number | null>(null);
  if (config.data && dirty.size === 0 && seededRevision.current !== serverRevision) {
    seededRevision.current = serverRevision ?? null;
    seedFrom(config.data);
  }

  const sections = config.data?.sections ?? [];
  const { section: sectionParam } = useParams({ strict: false });
  const requestedSection = typeof sectionParam === "string" ? sectionParam : "";
  const sectionFromUrl = canonicalSection(requestedSection);
  const firstSection = sections[0];
  const active =
    sectionFromUrl && sections.includes(sectionFromUrl) ? sectionFromUrl : firstSection;

  useEffect(() => {
    setSaveError(null);
  }, [active]);

  // Dirty keys can span sections (switching sections keeps this component and
  // the draft mounted), so report every affected section to the sidebar.
  const allEntries = useMemo(() => config.data?.entries ?? [], [config.data?.entries]);
  const dirtySections = useMemo(() => {
    const result = new Set<string>();
    for (const key of dirty) {
      const entry = allEntries.find((item) => item.key === key);
      if (entry && !entry.secret) result.add(entry.section);
    }
    return result;
  }, [dirty, allEntries]);
  useEffect(() => {
    reportDirtySections(dirtySections);
  }, [dirtySections, reportDirtySections]);
  useEffect(() => () => reportDirtySections(new Set()), [reportDirtySections]);

  // Leaving /settings unmounts the draft; switching sections does not. Block
  // only the former, and let the browser guard reloads/tab closes. The callbacks
  // are memoized because useBlocker re-registers its blocker whenever they
  // change identity.
  const dirtyCount = dirty.size;
  const shouldBlockFn = useCallback(
    ({ current, next }: { current: { pathname: string }; next: { pathname: string } }) => {
      if (dirtyCount === 0) return false;
      return !(isSettingsSectionPath(current.pathname) && isSettingsSectionPath(next.pathname));
    },
    [dirtyCount],
  );
  const blocker = useBlocker({
    shouldBlockFn,
    enableBeforeUnload: dirtyCount > 0,
    withResolver: true,
  });

  // Stale or unknown section in the URL: normalize it to the first section.
  if (firstSection && requestedSection !== active) {
    return <Navigate to="/settings/$section" params={{ section: active }} replace />;
  }

  const sectionEntries = (config.data?.entries ?? []).filter(
    (entry) => entry.section === active && !entry.ui_hidden,
  );
  const values = sectionEntries.filter((entry) => !entry.secret);
  const secrets = sectionEntries.filter((entry) => entry.secret);
  const sectionDirty = [...dirty].filter((key) =>
    sectionEntries.some((entry) => entry.key === key && !entry.secret),
  );

  const change = (key: string, value: unknown) => {
    const entry = allEntries.find((item) => item.key === key);
    setDraft((prev) => ({ ...prev, [key]: value }));
    setDirty((prev) => {
      const next = new Set(prev);
      // Editing back to the saved value is not a dirty change. List drafts are
      // comma-separated text, so compare them with their baseline normalized.
      const unchanged = entry
        ? configValuesEqual(entry, value, baseline[key])
        : valuesEqual(value, baseline[key]);
      if (unchanged) next.delete(key);
      else next.add(key);
      return next;
    });
    setFieldErrors((prev) => ({ ...prev, [key]: "" }));
    setSaveError(null);
    setConflictNotice(null);
    setRestartNotice([]);
  };

  const discard = () => {
    setDraft(baseline);
    setDirty(new Set());
    setFieldErrors({});
    setSaveError(null);
    setConflictNotice(null);
    setRestartNotice([]);
  };

  const reseedAfterConflict = async () => {
    const fresh = await config.refetch();
    if (fresh.data) {
      seededRevision.current = fresh.data.revision;
      seedFrom(fresh.data);
    }
    setConflictNotice("Server values loaded; unsaved changes discarded.");
    setRestartNotice([]);
  };

  // A secret write can conflict on its own revision even when the text fields
  // are untouched. Refresh before retrying so the dialog uses a current revision.
  const refreshRevision = async (): Promise<number> => {
    const fresh = await config.refetch();
    const next = fresh.data?.revision ?? revision;
    setRevision(next);
    return next;
  };

  /** Saves the active section; resolves true when the draft is clean. */
  const save = async (): Promise<boolean> => {
    if (sectionDirty.length === 0) return true;
    setSaveError(null);
    setConflictNotice(null);

    const errors: Record<string, string> = {};
    for (const entry of values) {
      if (!dirty.has(entry.key)) continue;
      const message = validateConfigValue(entry, draft[entry.key]);
      if (message) errors[entry.key] = message;
    }
    setFieldErrors(errors);
    if (Object.keys(errors).length > 0) {
      setSaveError("Fix the highlighted fields before saving.");
      return false;
    }

    const savedKeys = [...sectionDirty];
    const changes: Record<string, unknown> = {};
    for (const key of savedKeys) changes[key] = draft[key];
    try {
      const result = await update.mutateAsync({ changes, expected_revision: revision });
      setRevision(result.revision);
      // Only the saved section becomes clean: edits in other sections keep
      // their drafts and "(unsaved)" markers. Their baseline moves to the
      // accepted values so editing them back compares against the new server
      // state instead of the stale seed.
      setDirty((prev) => {
        const next = new Set(prev);
        for (const key of savedKeys) next.delete(key);
        return next;
      });
      setBaseline((prev) => ({ ...prev, ...changes }));
      await config.refetch();
      setRestartNotice(result.restart_required ?? []);
      toast.success("Settings saved");
      return true;
    } catch (err) {
      if (isConflict(err) || isNotFound(err)) {
        await reseedAfterConflict();
        return false;
      }
      const formatted = formatApiError(err);
      setSaveError(
        formatted.detail ? `${formatted.message} ${formatted.detail}` : formatted.message,
      );
      return false;
    }
  };

  // "Save and leave" is only offered when every dirty key belongs to the
  // active section; otherwise only discarding can leave without losing edits.
  const canSaveAndLeave = sectionDirty.length > 0 && sectionDirty.length === dirty.size;
  const saveAndLeave = async () => {
    if (await save()) blocker.proceed?.();
  };

  return (
    <PageLayout
      title="Settings"
      subtitle="System-wide configuration, stored in Postgres and audited"
      actions={
        <Button
          size="sm"
          variant="secondary"
          loading={reload.isPending}
          onClick={async () => {
            try {
              const result = await reload.mutateAsync();
              setRevision(result.revision);
              await config.refetch();
              toast.success("Configuration reloaded");
            } catch (err) {
              toast.error("Reload failed", { description: errorDetail(err) });
            }
          }}
        >
          <RotateCw className="mr-1.5 h-3.5 w-3.5" aria-hidden="true" />
          Reload from DB
        </Button>
      }
    >
      <div className="flex flex-col gap-6">
        <Card>
          <CardHeader
            title={
              active ? formatSectionLabel(active, config.data?.section_labels) : "Configuration"
            }
            description='Changes marked "restart required" apply on next app start; others hot-reload across replicas.'
            actions={<RevisionBadge revision={revision} />}
          />
          <CardBody>
            {conflictNotice ? <ConflictPanel>{conflictNotice}</ConflictPanel> : null}
            {config.isError ? (
              <ApiErrorView
                error={config.error}
                title="Could not load configuration"
                onRetry={() => void config.refetch()}
              />
            ) : config.isLoading ? (
              <p className="text-sm text-fg-muted">Loading configuration…</p>
            ) : (
              <div className="flex flex-col gap-4">
                {values.length === 0 && secrets.length === 0 ? (
                  <EmptyState
                    icon={<SettingsIcon className="h-8 w-8" />}
                    title="No settings in this section"
                  />
                ) : null}

                <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
                  {values.map((entry) => (
                    <ConfigField
                      key={entry.key}
                      entry={entry}
                      value={draft[entry.key]}
                      error={fieldErrors[entry.key]}
                      onChange={(value) => change(entry.key, value)}
                    />
                  ))}
                </div>

                {secrets.length > 0 ? (
                  <div className="flex flex-col gap-2">
                    <p className="text-xs font-medium text-fg-muted">
                      Secrets (encrypted in Postgres, write-only)
                    </p>
                    {secrets.map((entry) => (
                      <SecretConfigRow
                        key={entry.key}
                        entry={entry}
                        onRotate={() => setRotating(entry)}
                        onClear={() => setClearing(entry)}
                      />
                    ))}
                  </div>
                ) : null}

                {restartNotice.length > 0 ? (
                  <Alert variant="warning" role="status">
                    Restart mcp-gateway to apply:{" "}
                    {restartNotice
                      .map(
                        (key) =>
                          config.data?.entries.find((entry) => entry.key === key)?.label ?? key,
                      )
                      .join(", ")}
                    .
                  </Alert>
                ) : null}

                {saveError ? (
                  <div role="alert" className="flex flex-wrap items-center gap-3">
                    <p className="text-xs text-danger-700">{saveError}</p>
                    <Button size="sm" variant="secondary" onClick={() => void config.refetch()}>
                      Refresh values
                    </Button>
                  </div>
                ) : null}

                <div className="flex items-center gap-2">
                  <Button
                    onClick={save}
                    loading={update.isPending}
                    disabled={sectionDirty.length === 0}
                  >
                    Save section
                  </Button>
                  <Button variant="secondary" onClick={discard} disabled={dirty.size === 0}>
                    Discard changes
                  </Button>
                  {sectionDirty.length > 0 ? (
                    <span className="text-xs text-fg-muted">{sectionDirty.length} unsaved</span>
                  ) : null}
                </div>
              </div>
            )}
          </CardBody>
        </Card>

        {rotating ? (
          <RotateSecretDialog
            entry={rotating}
            revision={revision}
            onRevisionRefresh={refreshRevision}
            onClose={() => setRotating(null)}
            onSaved={(nextRevision) => {
              setRevision(nextRevision);
              setRotating(null);
              void config.refetch();
              toast.success(`${rotating.key} updated`);
            }}
          />
        ) : null}

        <ConfirmDialog
          open={clearing !== null}
          onOpenChange={(open) => !open && setClearing(null)}
          title={`Clear ${clearing?.key ?? "secret"}?`}
          description="The stored value will be removed. Downstream features that need it will fall back to defaults or be disabled."
          confirmLabel="Clear secret"
          loading={clearSecret.isPending}
          onConfirm={() => {
            if (!clearing) return;
            void clearSecret
              .mutateAsync({ key: clearing.key, expectedRevision: revision })
              .then((result) => {
                setRevision(result.revision);
                setClearing(null);
                void config.refetch();
                toast.success(`${clearing.key} cleared`);
              })
              .catch(async (err) => {
                if (isConflict(err) || isNotFound(err)) {
                  const next = await refreshRevision();
                  setConflictNotice(
                    `Configuration changed (revision ${next}). Latest values are loaded; try clearing the secret again.`,
                  );
                  return;
                }
                toast.error("Failed to clear secret", { description: errorDetail(err) });
              });
          }}
        />

        {blocker.status === "blocked" ? (
          <Dialog
            open
            onOpenChange={(open) => {
              if (!open) blocker.reset?.();
            }}
            title="Unsaved settings changes"
            description="Leaving this page discards edits that have not been saved."
          >
            <div className="flex flex-col gap-4">
              <p className="text-sm text-fg-muted">
                Unsaved sections:{" "}
                {[...dirtySections]
                  .map((section) => formatSectionLabel(section, config.data?.section_labels))
                  .join(", ")}
                .
              </p>
              {saveError ? (
                <p role="alert" className="text-xs text-danger-700">
                  {saveError}
                </p>
              ) : null}
              <div className="flex flex-wrap justify-end gap-2">
                <Button variant="secondary" onClick={() => blocker.reset?.()}>
                  Keep editing
                </Button>
                {canSaveAndLeave ? (
                  <Button onClick={() => void saveAndLeave()} loading={update.isPending}>
                    Save section and leave
                  </Button>
                ) : null}
                <Button variant="danger" onClick={() => blocker.proceed?.()}>
                  Discard and leave
                </Button>
              </div>
            </div>
          </Dialog>
        ) : null}
      </div>
    </PageLayout>
  );
}

function RotateSecretDialog({
  entry,
  revision,
  onRevisionRefresh,
  onClose,
  onSaved,
}: {
  entry: ConfigEntryOut;
  revision: number;
  onRevisionRefresh: () => Promise<number>;
  onClose: () => void;
  onSaved: (revision: number) => void;
}) {
  const mutation = useSetConfigSecret();
  const [currentRevision, setCurrentRevision] = useState(revision);
  const [value, setValue] = useState("");
  const [confirm, setConfirm] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const save = async () => {
    setError(null);
    if (!value) {
      setError("Value is required.");
      return;
    }
    if (value !== confirm) {
      setError("Values do not match.");
      return;
    }
    try {
      const result = await mutation.mutateAsync({
        key: entry.key,
        value,
        expectedRevision: currentRevision,
      });
      onSaved(result.revision);
    } catch (err) {
      if (isConflict(err) || isNotFound(err)) {
        const next = await onRevisionRefresh();
        setCurrentRevision(next);
        setNotice("The configuration changed. Latest values are loaded — try again.");
        return;
      }
      setError(errorDetail(err));
    }
  };

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()} title={`Set ${entry.label}`}>
      <div className="flex flex-col gap-4">
        <p className="text-xs text-fg-muted">
          Encrypted at rest and write-only — the value cannot be displayed again.
        </p>
        <Field label="New value" htmlFor="secret-value">
          <Input
            id="secret-value"
            type="password"
            value={value}
            onChange={(e) => setValue(e.target.value)}
            autoComplete="new-password"
          />
        </Field>
        <Field label="Confirm value" htmlFor="secret-confirm">
          <Input
            id="secret-confirm"
            type="password"
            value={confirm}
            onChange={(e) => setConfirm(e.target.value)}
            autoComplete="new-password"
          />
        </Field>
        {notice ? <ConflictPanel>{notice}</ConflictPanel> : null}
        {error ? <p className="text-xs text-danger-700">{error}</p> : null}
        <div className="flex justify-end gap-2">
          <Button variant="secondary" onClick={onClose}>
            Cancel
          </Button>
          <Button onClick={save} loading={mutation.isPending}>
            Save secret
          </Button>
        </div>
      </div>
    </Dialog>
  );
}
