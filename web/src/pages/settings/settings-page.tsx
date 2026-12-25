import { Navigate, Outlet, useBlocker, useNavigate, useParams } from "@tanstack/react-router";
import { ErrorSummary, fieldErrorsToSummaryItems } from "@ui/layout/ErrorSummary";
import { PageLayout } from "@ui/layout/PageLayout";
import { SettingsGroup } from "@ui/layout/SettingsGroup";
import { SettingsNavSelect } from "@ui/layout/SettingsNavSelect";
import { SettingsSaveBar } from "@ui/layout/SettingsSaveBar";
import { Alert } from "@ui/ui/Alert";
import { Breadcrumbs } from "@ui/ui/Breadcrumbs";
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
import { errorDetail, formatApiError, isConflict, isNotFound } from "../../api/errors";
import { useConfig, useReloadConfig, useUpdateConfig } from "../../api/hooks";
import type { ConfigEntryOut, ConfigListOut } from "../../api/types";
import {
  ConfigField,
  configValuesEqual,
  validateConfigValue,
  valuesEqual,
} from "../../components/config/config-field";
import {
  KEEP_SECRET,
  SecretConfigRow,
  type SecretDraft,
} from "../../components/config/secret-config-row";
import {
  groupCondition,
  groupSectionEntries,
  isConditionActive,
  type SettingsGroupCounts,
  SettingsGroupSummary,
  shouldExpandGroup,
} from "../../components/config/settings-group";
import { useSettingsDraft } from "../../contexts/settings-draft-context";
import { canonicalSection, formatSectionLabel } from "../../lib/settings-sections";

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

/** Long inputs (URLs, lists) use the full grid width; short controls share a row. */
function isFullWidthEntry(entry: ConfigEntryOut): boolean {
  return entry.type === "string" || entry.type === "string_list";
}

function listValue(value: unknown): string[] {
  if (Array.isArray(value)) return value.map((item) => String(item).trim()).filter(Boolean);
  if (typeof value === "string") {
    return value
      .split(",")
      .map((item) => item.trim())
      .filter(Boolean);
  }
  return [];
}

interface CrossFieldWarning {
  /** Config keys involved; the warning renders where any of them lives. */
  keys: string[];
  message: string;
}

/**
 * Client-side mirrors of invariants the backend enforces (or that silently
 * disable a feature) so the operator sees them before saving.
 */
export function crossFieldWarnings(
  values: Record<string, unknown>,
  entryByKey: ReadonlyMap<string, ConfigEntryOut>,
): CrossFieldWarning[] {
  const warnings: CrossFieldWarning[] = [];
  const baseUrl = String(values.public_base_url ?? "");
  if (baseUrl.startsWith("https://") && values.session_cookie_secure !== true) {
    warnings.push({
      keys: ["public_base_url", "session_cookie_secure"],
      message:
        "public_base_url uses HTTPS but the session cookie is not Secure; the backend rejects this combination.",
    });
  }
  if (values.agent_auth_mode === "oauth2") {
    if (!String(values.oidc_issuer_url ?? "").trim()) {
      warnings.push({
        keys: ["agent_auth_mode", "oidc_issuer_url"],
        message: "OAuth2 agent auth is selected but the OIDC issuer URL is empty.",
      });
    }
    if (!String(values.oidc_audience ?? "").trim() && !String(values.oidc_client_id ?? "").trim()) {
      warnings.push({
        keys: ["agent_auth_mode", "oidc_audience"],
        message:
          "OAuth2 agent auth is selected but both the OIDC audience and client ID are empty.",
      });
    }
  }
  if (
    entryByKey.has("skills_sync_allowed_hosts") &&
    listValue(values.skills_sync_allowed_hosts).length === 0
  ) {
    warnings.push({
      keys: ["skills_sync_allowed_hosts"],
      message: "The skills host allowlist is empty, so every skill source is blocked.",
    });
  }
  return warnings;
}

function readHashTarget(): string {
  return typeof window === "undefined" ? "" : window.location.hash.replace(/^#/, "");
}

export function SettingsPage() {
  const { reportDirtySections } = useSettingsDraft();
  const config = useConfig();
  const update = useUpdateConfig();
  const reload = useReloadConfig();
  const navigate = useNavigate();

  const [baseline, setBaseline] = useState<Record<string, unknown>>({});
  const [draft, setDraft] = useState<Record<string, unknown>>({});
  const [dirty, setDirty] = useState<Set<string>>(new Set());
  const [revision, setRevision] = useState<number>(0);
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [saveError, setSaveError] = useState<string | null>(null);
  const [conflictNotice, setConflictNotice] = useState<string | null>(null);
  const [restartNotice, setRestartNotice] = useState<string[]>([]);
  const [secretDrafts, setSecretDrafts] = useState<Record<string, SecretDraft>>({});
  const [rotating, setRotating] = useState<ConfigEntryOut | null>(null);
  const [clearing, setClearing] = useState<ConfigEntryOut | null>(null);
  const [confirmDiscardAll, setConfirmDiscardAll] = useState(false);
  const [manualGroups, setManualGroups] = useState<Record<string, boolean>>({});
  const [pendingFocus, setPendingFocus] = useState<string | null>(null);
  const [hashTarget, setHashTarget] = useState<string>(readHashTarget);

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
    setSecretDrafts({});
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

  // Reset the section-level error banner when the route moves to another section.
  // biome-ignore lint/correctness/useExhaustiveDependencies: active is the trigger; it is not read inside.
  useEffect(() => {
    setSaveError(null);
  }, [active]);

  // Hash deep links (/settings/<section>#<group-id>) expand a group and scroll
  // to it. A section switch drops a stale hash from view but not from the URL.
  useEffect(() => {
    const onHashChange = () => setHashTarget(readHashTarget());
    window.addEventListener("hashchange", onHashChange);
    return () => window.removeEventListener("hashchange", onHashChange);
  }, []);
  // Only a switch between two known sections drops the hash target. The first
  // resolution from undefined (config data still loading) must keep it: on a
  // hard load `active` is undefined until /api/admin/config resolves, and
  // clearing there would collapse the deep-linked group after one render.
  const previousActive = useRef<string | undefined>(undefined);
  useEffect(() => {
    if (!active) return;
    if (previousActive.current === undefined) {
      previousActive.current = active;
      return;
    }
    if (previousActive.current === active) return;
    previousActive.current = active;
    setHashTarget("");
  }, [active]);

  // Dirty keys can span sections (switching sections keeps this component and
  // the draft mounted), so report every affected section to the sidebar.
  const allEntries = useMemo(() => config.data?.entries ?? [], [config.data?.entries]);
  const entryByKey = useMemo(
    () => new Map(allEntries.map((entry) => [entry.key, entry])),
    [allEntries],
  );
  const dirtySections = useMemo(() => {
    const result = new Set<string>();
    for (const key of dirty) {
      const entry = entryByKey.get(key);
      if (entry) result.add(entry.section);
    }
    return result;
  }, [dirty, entryByKey]);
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

  const sectionEntries = (config.data?.entries ?? []).filter(
    (entry) => entry.section === active && !entry.ui_hidden,
  );
  const values = sectionEntries.filter((entry) => !entry.secret);
  const secrets = sectionEntries.filter((entry) => entry.secret);
  const sectionDirty = [...dirty].filter((key) =>
    sectionEntries.some((entry) => entry.key === key),
  );
  const groups = useMemo(() => groupSectionEntries(sectionEntries), [sectionEntries]);
  const advancedKeys = useMemo(
    () =>
      new Set(
        groups
          .filter((group) => group.advanced)
          .flatMap((group) => [...group.entries, ...group.secrets].map((entry) => entry.key)),
      ),
    [groups],
  );
  const advancedDirtyCount = sectionDirty.filter((key) => advancedKeys.has(key)).length;

  const sectionLabel = active
    ? formatSectionLabel(active, config.data?.section_labels)
    : "Configuration";

  const change = (key: string, value: unknown) => {
    const entry = entryByKey.get(key);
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

  /** Keep/replace/clear a write-only secret in the draft; nothing is written yet. */
  const changeSecret = (entry: ConfigEntryOut, next: SecretDraft) => {
    setSecretDrafts((prev) => {
      const copy = { ...prev };
      if (next.action === "keep") delete copy[entry.key];
      else copy[entry.key] = next;
      return copy;
    });
    setDirty((prev) => {
      const set = new Set(prev);
      const pending = next.action === "replace" || (next.action === "clear" && entry.configured);
      if (pending) set.add(entry.key);
      else set.delete(entry.key);
      return set;
    });
    setFieldErrors((prev) => ({ ...prev, [entry.key]: "" }));
    setSaveError(null);
    setConflictNotice(null);
    setRestartNotice([]);
  };

  /** Server state with the pending draft action applied (never the value). */
  const secretConfigured = (entry: ConfigEntryOut): boolean => {
    const pending = secretDrafts[entry.key];
    if (pending?.action === "replace") return true;
    if (pending?.action === "clear") return false;
    return entry.configured;
  };

  /** Reset only the active section; other sections keep their drafts. */
  const discardSection = () => {
    const keys = new Set(sectionDirty);
    const valueKeys = [...keys].filter((key) => !entryByKey.get(key)?.secret);
    setDraft((prev) => {
      const next = { ...prev };
      for (const key of valueKeys) next[key] = baseline[key];
      return next;
    });
    setDirty((prev) => {
      const next = new Set(prev);
      for (const key of keys) next.delete(key);
      return next;
    });
    setSecretDrafts((prev) => {
      const next = { ...prev };
      for (const key of keys) delete next[key];
      return next;
    });
    setFieldErrors((prev) => {
      const next = { ...prev };
      for (const key of keys) next[key] = "";
      return next;
    });
    setSaveError(null);
    setConflictNotice(null);
    setRestartNotice([]);
  };

  /** Reset every section (leave dialog / confirmed overflow action). */
  const discardAll = () => {
    setDraft(baseline);
    setDirty(new Set());
    setSecretDrafts({});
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

  /** Saves the active section (values and draft secrets); true when clean. */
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
    for (const entry of secrets) {
      if (!dirty.has(entry.key)) continue;
      const pending = secretDrafts[entry.key];
      if (pending?.action === "replace" && !pending.value) {
        errors[entry.key] = "Enter a secret value.";
      }
    }
    setFieldErrors(errors);
    if (Object.keys(errors).length > 0) {
      setSaveError("Fix the highlighted fields before saving.");
      return false;
    }

    const savedKeys = [...sectionDirty];
    const changes: Record<string, unknown> = {};
    const secretChanges: Record<string, string | null> = {};
    for (const key of savedKeys) {
      if (entryByKey.get(key)?.secret) {
        const pending = secretDrafts[key];
        if (pending?.action === "replace") secretChanges[key] = pending.value;
        else if (pending?.action === "clear") secretChanges[key] = null;
      } else {
        changes[key] = draft[key];
      }
    }
    try {
      const result = await update.mutateAsync({
        changes,
        secrets: secretChanges,
        expected_revision: revision,
      });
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
      setSecretDrafts((prev) => {
        const next = { ...prev };
        for (const key of savedKeys) if (entryByKey.get(key)?.secret) delete next[key];
        return next;
      });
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
    } finally {
      // Drop the mutation variables so saved secret plaintext does not linger
      // in the React Query cache until garbage collection.
      update.reset();
    }
  };

  // "Save and leave" is only offered when every dirty key belongs to the
  // active section; otherwise only discarding can leave without losing edits.
  const canSaveAndLeave = sectionDirty.length > 0 && sectionDirty.length === dirty.size;
  const saveAndLeave = async () => {
    if (await save()) blocker.proceed?.();
  };

  const sectionErrorMap = Object.fromEntries(
    sectionEntries
      .filter((entry) => fieldErrors[entry.key])
      .map((entry) => [entry.key, fieldErrors[entry.key]]),
  );
  const errorItems = fieldErrorsToSummaryItems(sectionErrorMap, {
    order: sectionEntries.map((entry) => entry.key),
    fieldIdByName: Object.fromEntries(
      sectionEntries.map((entry) => [entry.key, `config-${entry.key}`]),
    ),
    labelByName: Object.fromEntries(sectionEntries.map((entry) => [entry.key, entry.label])),
  });

  const firstErrorKey = sectionEntries.find((entry) => fieldErrors[entry.key])?.key ?? "";
  useEffect(() => {
    if (!firstErrorKey) return;
    document.getElementById(`config-${firstErrorKey}`)?.focus();
  }, [firstErrorKey]);

  // The shared ErrorSummary focuses the linked field itself, but a field inside
  // a manually collapsed group is hidden and that focus is a no-op. Re-open the
  // target group (only an explicit collapse is overridden) and focus once it is
  // rendered; ordinary navigation keeps respecting a manual collapse. The
  // listener is attached natively because the wrapper is not interactive - the
  // summary's own links are.
  const errorSummaryRef = useRef<HTMLDivElement>(null);
  const revealErrorField = useCallback(
    (event: Event) => {
      const anchor = (event.target as HTMLElement).closest("a");
      const fieldId = anchor?.getAttribute("href")?.replace(/^#/, "") ?? "";
      if (!fieldId.startsWith("config-")) return;
      const key = fieldId.slice("config-".length);
      const groupKey = `${active}:${entryByKey.get(key)?.ui_group ?? "section"}`;
      setManualGroups((prev) => (prev[groupKey] === false ? { ...prev, [groupKey]: true } : prev));
      setPendingFocus(fieldId);
    },
    [active, entryByKey],
  );
  const hasFieldErrors = errorItems.length > 0;
  useEffect(() => {
    const node = errorSummaryRef.current;
    if (!hasFieldErrors || !node) return;
    node.addEventListener("click", revealErrorField);
    return () => node.removeEventListener("click", revealErrorField);
  }, [hasFieldErrors, revealErrorField]);
  useEffect(() => {
    if (!pendingFocus) return;
    document.getElementById(pendingFocus)?.focus();
    setPendingFocus(null);
  }, [pendingFocus]);

  // Re-run when the section switches or entries load so a deep link can scroll
  // to a group that was not rendered on the first pass.
  // biome-ignore lint/correctness/useExhaustiveDependencies: active and the revision are render triggers, not reads.
  useEffect(() => {
    if (!hashTarget) return;
    const element = document.getElementById(hashTarget);
    if (!element) return;
    element.scrollIntoView?.({ block: "start", behavior: "smooth" });
    if (hashTarget.startsWith("config-")) (element as HTMLElement).focus?.();
  }, [hashTarget, active, config.data?.revision]);

  // Stale or unknown section in the URL (including legacy aliases): normalize
  // it to the first section, keeping a group hash so the deep link survives.
  if (firstSection && requestedSection !== active) {
    return (
      <Navigate
        to="/settings/$section"
        params={{ section: active }}
        hash={hashTarget || undefined}
        replace
      />
    );
  }

  const warnings = crossFieldWarnings(draft, entryByKey).filter((warning) =>
    warning.keys.some((key) => entryByKey.get(key)?.section === active),
  );

  const countsFor = (group: (typeof groups)[number]): SettingsGroupCounts => {
    const keys = [...group.entries, ...group.secrets].map((entry) => entry.key);
    const configuredSecrets = group.secrets.filter(secretConfigured).length;
    return {
      customised: group.entries.filter((entry) => {
        if (entry.default === null || entry.default === undefined) return false;
        const current = dirty.has(entry.key) ? draft[entry.key] : entry.value;
        return !configValuesEqual(entry, current, entry.default);
      }).length,
      unsaved: keys.filter((key) => dirty.has(key)).length,
      restartPending: keys.filter((key) => entryByKey.get(key)?.pending_restart).length,
      errors: keys.filter((key) => fieldErrors[key]).length,
      configuredSecrets,
      totalSecrets: group.secrets.length,
      unconfiguredSecrets: group.secrets.length - configuredSecrets,
    };
  };

  return (
    <PageLayout
      title="Settings"
      subtitle="System-wide configuration, stored in Postgres and audited"
      breadcrumbs={
        active ? (
          <Breadcrumbs
            items={[
              { label: "Settings", to: "/settings" },
              { label: formatSectionLabel(active, config.data?.section_labels) },
            ]}
          />
        ) : undefined
      }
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
        <SettingsNavSelect
          className="md:hidden"
          label="Section"
          options={sections.map((section) => ({
            value: section,
            label: formatSectionLabel(section, config.data?.section_labels),
          }))}
          value={active ?? ""}
          onChange={(section) => void navigate({ to: "/settings/$section", params: { section } })}
        />

        <Card>
          <CardHeader
            title={sectionLabel}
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
                {errorItems.length > 0 ? (
                  <div ref={errorSummaryRef}>
                    <ErrorSummary errors={errorItems} heading="There is a problem" />
                  </div>
                ) : null}

                {warnings.length > 0 ? (
                  <Alert variant="warning">
                    <ul className="list-disc space-y-1 pl-4">
                      {warnings.map((warning) => (
                        <li key={warning.message}>{warning.message}</li>
                      ))}
                    </ul>
                  </Alert>
                ) : null}

                {values.length === 0 && secrets.length === 0 ? (
                  <EmptyState
                    icon={<SettingsIcon className="h-8 w-8" />}
                    title="No settings in this section"
                  />
                ) : null}

                {groups.map((group) => {
                  const condition = groupCondition(group);
                  const conditionActive = condition ? isConditionActive(condition, draft) : true;
                  const counts = countsFor(group);
                  const groupKey = `${active}:${group.id}`;
                  const open = shouldExpandGroup({
                    group,
                    condition,
                    conditionActive,
                    hashTarget,
                    manual: manualGroups[groupKey],
                    counts,
                  });
                  const controller = condition ? entryByKey.get(condition.key) : undefined;
                  const conditionLabel = condition
                    ? `${controller?.label ?? condition.key} is ${condition.equals}`
                    : null;
                  const body = (
                    <div className="flex flex-col gap-4">
                      {group.entries.length > 0 ? (
                        <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
                          {group.entries.map((entry) => (
                            <div
                              key={entry.key}
                              className={isFullWidthEntry(entry) ? "lg:col-span-2" : undefined}
                            >
                              <ConfigField
                                entry={entry}
                                value={draft[entry.key]}
                                error={fieldErrors[entry.key]}
                                onChange={(value) => change(entry.key, value)}
                              />
                            </div>
                          ))}
                        </div>
                      ) : null}

                      {group.secrets.length > 0 ? (
                        <div className="flex flex-col gap-2">
                          <p className="text-xs font-medium text-fg-muted">
                            Secret changes are saved with this section; values are encrypted in
                            Postgres and write-only.
                          </p>
                          {group.secrets.map((entry) => (
                            <SecretConfigRow
                              key={entry.key}
                              entry={entry}
                              draft={secretDrafts[entry.key] ?? KEEP_SECRET}
                              onEdit={() => setRotating(entry)}
                              onClear={() => setClearing(entry)}
                              onCancel={() => changeSecret(entry, KEEP_SECRET)}
                            />
                          ))}
                        </div>
                      ) : null}
                    </div>
                  );

                  // Older fixtures/API payloads without group metadata render
                  // exactly as before: one flat block, no redundant heading.
                  if (groups.length === 1 && group.id === "section" && !group.label) {
                    return <div key={group.id}>{body}</div>;
                  }
                  return (
                    <SettingsGroup
                      key={group.id}
                      id={group.id}
                      title={group.advanced ? `Advanced: ${group.label}` : group.label}
                      description={
                        condition && !conditionActive && conditionLabel
                          ? `Used when ${conditionLabel}. These fields stay available but are not required right now.`
                          : undefined
                      }
                      summary={<SettingsGroupSummary counts={counts} />}
                      open={open}
                      onOpenChange={(next) =>
                        setManualGroups((prev) => ({ ...prev, [groupKey]: next }))
                      }
                    >
                      {body}
                    </SettingsGroup>
                  );
                })}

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

                <SettingsSaveBar
                  className="-mx-5 -mb-5 mt-2 rounded-b-card px-5"
                  dirty={sectionDirty.length > 0}
                  saving={update.isPending}
                  saveLabel="Save section"
                  discardLabel="Discard section"
                  onSave={() => void save()}
                  onDiscard={discardSection}
                  summary={
                    <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                      <span>
                        {sectionDirty.length > 0
                          ? `${sectionDirty.length} unsaved${advancedDirtyCount > 0 ? ` (${advancedDirtyCount} in Advanced)` : ""}`
                          : "No unsaved changes in this section"}
                      </span>
                      {dirty.size > sectionDirty.length ? (
                        <button
                          type="button"
                          className="focus-ring rounded-sm text-danger-700 underline underline-offset-2"
                          onClick={() => setConfirmDiscardAll(true)}
                        >
                          Discard all changes ({dirty.size})
                        </button>
                      ) : null}
                    </div>
                  }
                />
              </div>
            )}
          </CardBody>
        </Card>

        {rotating ? (
          <SecretDraftDialog
            entry={rotating}
            onClose={() => setRotating(null)}
            onApply={(value) => {
              changeSecret(rotating, { action: "replace", value });
              setRotating(null);
            }}
          />
        ) : null}

        <ConfirmDialog
          open={clearing !== null}
          onOpenChange={(open) => !open && setClearing(null)}
          title={`Clear ${clearing?.label ?? "secret"}?`}
          description={
            clearing
              ? `The stored value for "${clearing.label}" will be removed when this section is saved. ${clearing.description} Downstream features that need it will fall back to defaults or be disabled.`
              : "The stored value will be removed when the section is saved."
          }
          confirmLabel="Clear on save"
          onConfirm={() => {
            if (!clearing) return;
            changeSecret(clearing, { action: "clear" });
            setClearing(null);
          }}
        />

        <ConfirmDialog
          open={confirmDiscardAll}
          onOpenChange={setConfirmDiscardAll}
          title="Discard all unsaved changes?"
          description={`This resets ${dirty.size} unsaved ${dirty.size === 1 ? "change" : "changes"} across ${dirtySections.size} ${dirtySections.size === 1 ? "section" : "sections"}. Other sections cannot be recovered.`}
          confirmLabel="Discard all"
          onConfirm={() => {
            discardAll();
            setConfirmDiscardAll(false);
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
              {dirtySections.size > 1 ? (
                <p className="text-xs text-fg-muted">
                  Discarding now loses edits in {dirtySections.size} sections.
                </p>
              ) : null}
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
                  {dirtySections.size > 1 ? "Discard all and leave" : "Discard and leave"}
                </Button>
              </div>
            </div>
          </Dialog>
        ) : null}
      </div>
    </PageLayout>
  );
}

function SecretDraftDialog({
  entry,
  onClose,
  onApply,
}: {
  entry: ConfigEntryOut;
  onClose: () => void;
  onApply: (value: string) => void;
}) {
  const [value, setValue] = useState("");
  const [confirm, setConfirm] = useState("");
  const [error, setError] = useState<string | null>(null);

  const apply = () => {
    setError(null);
    if (!value) {
      setError("Value is required.");
      return;
    }
    if (value !== confirm) {
      setError("Values do not match.");
      return;
    }
    onApply(value);
  };

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()} title={`Set ${entry.label}`}>
      <div className="flex flex-col gap-4">
        <p className="text-xs text-fg-muted">
          Encrypted at rest and write-only — the value cannot be displayed again. This change is
          kept in the section draft and saved with the form.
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
        {error ? <p className="text-xs text-danger-700">{error}</p> : null}
        <div className="flex justify-end gap-2">
          <Button variant="secondary" onClick={onClose}>
            Cancel
          </Button>
          <Button onClick={apply}>Use in draft</Button>
        </div>
      </div>
    </Dialog>
  );
}
