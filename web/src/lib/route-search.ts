import { TIME_RANGES, type TimeRangeValue } from "../pages/audit/audit-range";

/**
 * TanStack Router `validateSearch` schemas for the primary list routes
 * (Wave 4 URL state). Plain validator functions — the installed
 * `@tanstack/react-router@1.170.46` accepts a `(search) => search` function
 * (ValidatorFn in router-core `validators.d.ts`); there is no schema library
 * dependency in this app, and none is added.
 *
 * Semantics shared by every validator here:
 * - Absent or invalid values fall back per-param to the pre-migration
 *   `useState` initial value, without discarding valid co-params. Validators
 *   never throw (a throw would make the router keep the raw unvalidated
 *   search — see `getSearchMiddlewares` in router-core).
 * - Unknown params are dropped from the *validated* output. The router
 *   middleware merges `{...rawSearch, ...validated}`, so unknown params stay
 *   in the URL/match exactly as they did before this change; strict
 *   `useSearch({ from })` only ever sees the keys below.
 * - Invalid/absent optional params are returned as explicit `undefined`,
 *   not omitted: omission would let the raw (possibly mis-typed, e.g.
 *   JSON-parsed) value survive the merge above into match search. The
 *   default serializer skips `undefined`, so URLs stay clean.
 * - Output fields are typed optional even when the runtime always sets the
 *   default-able ones, so pages derive with `?? default` (the T46/T47
 *   derive-on-every-render convention) and `stripSearchParams` can remove
 *   default-valued keys from URLs the user navigates to.
 * - Numeric params accept both the JSON-parsed number the router's default
 *   `parseSearch` produces (`?policy=3` -> `3`) and a digit string, and
 *   require a positive safe integer.
 */

export type { TimeRangeValue };

function positiveIntParam(value: unknown): number | undefined {
  if (typeof value === "number") {
    return Number.isSafeInteger(value) && value > 0 ? value : undefined;
  }
  if (typeof value === "string" && /^\d+$/.test(value.trim())) {
    const parsed = Number(value.trim());
    return Number.isSafeInteger(parsed) && parsed > 0 ? parsed : undefined;
  }
  return undefined;
}

function nonEmptyStringParam(value: unknown): string | undefined {
  return typeof value === "string" && value !== "" ? value : undefined;
}

// --- Audit (/audit): admin SQL editor + read-only user view ----------------

export interface AuditSearch {
  /** Time-range preset; defaults to "24h" (the old `useState` initial). */
  range?: TimeRangeValue;
  /** Admin SQL text. Absent = derive the seeded query from `range`. */
  q?: string;
  /** Read-only user audit filters (listUserAudit parameters). */
  operation?: string;
  tool?: string;
  status?: string;
  severity?: string;
  mcp?: number;
  dataset?: string;
  category?: string;
  action?: string;
}

export const AUDIT_DEFAULT_RANGE: TimeRangeValue = "24h";

export function validateAuditSearch(search: Record<string, unknown>): AuditSearch {
  const range = search.range;
  const validRange =
    typeof range === "string" && TIME_RANGES.some((item) => item.value === range)
      ? (range as TimeRangeValue)
      : undefined;
  // An explicitly empty `q` is kept: it is how a cleared SQL editor
  // serialises, and must not fall back to the seeded query on reload.
  return {
    range: validRange ?? AUDIT_DEFAULT_RANGE,
    q: typeof search.q === "string" ? search.q : undefined,
    operation: nonEmptyStringParam(search.operation),
    tool: nonEmptyStringParam(search.tool),
    status: nonEmptyStringParam(search.status),
    severity: nonEmptyStringParam(search.severity),
    mcp: positiveIntParam(search.mcp),
    dataset: nonEmptyStringParam(search.dataset),
    category: nonEmptyStringParam(search.category),
    action: nonEmptyStringParam(search.action),
  };
}

// --- Configured MCPs (/mcps/configured) ------------------------------------

export type McpHealthFilter = "all" | "needs_attention" | "connected" | "disabled" | "retrying";
export type McpEnabledFilter = "all" | "enabled" | "disabled";
export type McpSortKey = "attention" | "name" | "status" | "tools" | "last_seen" | "enabled";

export interface ConfiguredMcpSearch {
  /** Free-text search over name/catalog/endpoint/diagnostics. */
  q?: string;
  health?: McpHealthFilter;
  enabled?: McpEnabledFilter;
  sort?: McpSortKey;
}

const MCP_HEALTH_FILTERS: readonly McpHealthFilter[] = [
  "all",
  "needs_attention",
  "connected",
  "disabled",
  "retrying",
];
const MCP_ENABLED_FILTERS: readonly McpEnabledFilter[] = ["all", "enabled", "disabled"];
const MCP_SORT_KEYS: readonly McpSortKey[] = [
  "attention",
  "name",
  "status",
  "tools",
  "last_seen",
  "enabled",
];

export function validateConfiguredMcpSearch(search: Record<string, unknown>): ConfiguredMcpSearch {
  const health = search.health;
  const enabled = search.enabled;
  const sort = search.sort;
  return {
    q: nonEmptyStringParam(search.q) ? (search.q as string) : undefined,
    health:
      typeof health === "string" && MCP_HEALTH_FILTERS.includes(health as McpHealthFilter)
        ? (health as McpHealthFilter)
        : "all",
    enabled:
      typeof enabled === "string" && MCP_ENABLED_FILTERS.includes(enabled as McpEnabledFilter)
        ? (enabled as McpEnabledFilter)
        : "all",
    sort:
      typeof sort === "string" && MCP_SORT_KEYS.includes(sort as McpSortKey)
        ? (sort as McpSortKey)
        : "attention",
  };
}

// --- Policies (/policies): master-detail selection -------------------------

export interface PolicySearch {
  /** Id of the policy shown in the detail panel. Absent = nothing selected. */
  policy?: number;
}

export function validatePolicySearch(search: Record<string, unknown>): PolicySearch {
  return { policy: positiveIntParam(search.policy) };
}

// --- Catalog revisions (/mcps/revisions): master-detail selection --------

export interface RevisionSearch {
  /** Id of the revision shown in the detail panel. Absent = derived default. */
  revision?: number;
}

export function validateRevisionSearch(search: Record<string, unknown>): RevisionSearch {
  return { revision: positiveIntParam(search.revision) };
}
