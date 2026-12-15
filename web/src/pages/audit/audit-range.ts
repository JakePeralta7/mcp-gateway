import type { AuditEntry } from "../../api/types";

export const DEFAULT_QUERY = "SELECT * FROM audit_logs ORDER BY ts DESC";

export const TIME_RANGES = [
  { value: "1h", label: "Last hour", seconds: 3600 },
  { value: "24h", label: "Last 24 hours", seconds: 86_400 },
  { value: "7d", label: "Last 7 days", seconds: 604_800 },
  { value: "30d", label: "Last 30 days", seconds: 2_592_000 },
  { value: "all", label: "All time", seconds: null },
  { value: "custom", label: "Custom range…", seconds: null },
] as const;

export type TimeRangeValue = (typeof TIME_RANGES)[number]["value"];

export interface RangeBounds {
  from?: number;
  to?: number;
}

/**
 * Epoch bounds for a preset range. Presets only set a lower bound so a page
 * that stays open does not keep querying a stale "now" upper bound.
 */
export function rangeBounds(range: string, now = Date.now()): RangeBounds {
  const preset = TIME_RANGES.find((item) => item.value === range);
  if (!preset || preset.seconds == null) return {};
  return { from: Math.floor(now / 1000) - preset.seconds };
}

function escapeSql(value: string): string {
  return value.replace(/'/g, "''");
}

function escapeRegex(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/** Seed query for a time window. */
export function buildBaseQuery(range: RangeBounds): string {
  const clauses: string[] = [];
  if (range.from != null) clauses.push(`ts >= ${range.from}`);
  if (range.to != null) clauses.push(`ts <= ${range.to}`);
  const where = clauses.length > 0 ? ` WHERE ${clauses.join(" AND ")}` : "";
  return `SELECT * FROM audit_logs${where} ORDER BY ts DESC`;
}

interface WhereParts {
  prefix: string;
  conditions: string[];
  tail: string;
  semi: boolean;
}

const TAIL_KEYWORDS = /\b(ORDER\s+BY|GROUP\s+BY|LIMIT|FORMAT)\b/i;
const WHERE_KEYWORD = /\bWHERE\b/i;

/**
 * Split a simple SELECT into its WHERE conditions and everything after. Used to
 * edit the query text in place (the SQL editor is the single source of truth).
 */
function splitWhere(sql: string): WhereParts {
  const trimmed = sql.trimEnd();
  const semi = trimmed.endsWith(";");
  const core = (semi ? trimmed.slice(0, -1) : trimmed).trimEnd();

  const whereMatch = WHERE_KEYWORD.exec(core);
  const tailMatch = TAIL_KEYWORDS.exec(core);

  if (!whereMatch) {
    const cut = tailMatch ? tailMatch.index : core.length;
    return {
      prefix: core.slice(0, cut).trimEnd(),
      conditions: [],
      tail: core.slice(cut).trim(),
      semi,
    };
  }

  const bodyStart = whereMatch.index + whereMatch[0].length;
  const cut = tailMatch && tailMatch.index > whereMatch.index ? tailMatch.index : core.length;
  const body = core.slice(bodyStart, cut).trim();
  const conditions = body
    ? body
        .split(/\s+AND\s+/i)
        .map((part) => part.trim())
        .filter(Boolean)
    : [];

  return {
    prefix: core.slice(0, whereMatch.index).trimEnd(),
    conditions,
    tail: core.slice(cut).trim(),
    semi,
  };
}

function joinWhere({ prefix, conditions, tail, semi }: WhereParts): string {
  let out = prefix;
  if (conditions.length > 0) out += ` WHERE ${conditions.join(" AND ")}`;
  if (tail) out += ` ${tail}`;
  if (semi) out += ";";
  return out;
}

/**
 * Add or remove an equality condition (`field = 'value'`) in the query text.
 * Toggling is derived from the SQL itself — no separate selection state.
 */
export function toggleSqlCondition(sql: string, field: string, value: string): string {
  const parts = splitWhere(sql);
  const sqlValue = escapeSql(value);
  const target = new RegExp(`^${escapeRegex(field)}\\s*=\\s*'${escapeRegex(sqlValue)}'$`, "i");

  const exists = parts.conditions.some((condition) => target.test(condition));
  const conditions = exists
    ? parts.conditions.filter((condition) => !target.test(condition))
    : [...parts.conditions, `${field} = '${sqlValue}'`];

  return joinWhere({ ...parts, conditions });
}

/**
 * Extract the `ts >= …` / `ts <= …` bounds a query currently carries (the
 * inverse of `applyTimeBounds`). Used to label a `range=custom` deep link,
 * where no in-session picker state exists.
 */
export function parseTimeBounds(sql: string): RangeBounds {
  const bounds: RangeBounds = {};
  const from = /\bts\s*>=\s*(\d+)/i.exec(sql);
  const to = /\bts\s*<=\s*(\d+)/i.exec(sql);
  if (from) bounds.from = Number(from[1]);
  if (to) bounds.to = Number(to[1]);
  return bounds;
}

/** Strip LIMIT and OFFSET clauses from a query (gateway adds its own). */
export function stripLimitOffset(sql: string): string {
  return sql.replace(/\s+(LIMIT|OFFSET)\s+\d+/gi, "").trim();
}

/** Replace the `ts` bounds in the query without disturbing other conditions. */
export function applyTimeBounds(sql: string, range: RangeBounds): string {
  const parts = splitWhere(sql);
  const isTimeBound = (condition: string) => /^ts\s*(>=|<=)\s*\d+$/i.test(condition);
  const conditions = parts.conditions.filter((condition) => !isTimeBound(condition));

  if (range.from != null) conditions.unshift(`ts >= ${range.from}`);
  if (range.to != null) conditions.push(`ts <= ${range.to}`);

  return joinWhere({ ...parts, conditions });
}

function toEpochSeconds(value: unknown): number {
  if (typeof value === "number" && Number.isFinite(value)) {
    return value > 1e12 ? Math.floor(value / 1000) : Math.floor(value);
  }
  if (typeof value === "string" && value.trim()) {
    if (/^\d+$/.test(value.trim())) return toEpochSeconds(Number(value));
    const parsed = Date.parse(value);
    if (!Number.isNaN(parsed)) return Math.floor(parsed / 1000);
  }
  return 0;
}

function asString(value: unknown): string {
  return value == null ? "" : String(value);
}

/**
 * Custom SQL can select any column subset, so rows are normalised into the
 * same shape as the list API before they reach the results table.
 */
export function normalizeQueryRows(rows: Record<string, unknown>[]): AuditEntry[] {
  return rows.map((row, index) => {
    const actorType = asString(row.actor_type) || "unknown";
    const operation = asString(row.operation) || "unknown";
    let details: Record<string, unknown> | null = null;
    if (typeof row.details === "object" && row.details !== null) {
      details = row.details as Record<string, unknown>;
    } else if (typeof row.details === "string") {
      try {
        const parsed = JSON.parse(row.details);
        if (typeof parsed === "object" && parsed !== null) {
          details = parsed as Record<string, unknown>;
        }
      } catch {
        // Invalid JSON or empty string — leave as null
      }
    }
    const workspaceId =
      row.workspace_id == null || row.workspace_id === "" ? null : Number(row.workspace_id);

    return {
      id: asString(row.id) || `row-${index}`,
      ts: toEpochSeconds(row.ts),
      actor_type: actorType,
      actor_id: row.actor_id == null ? null : asString(row.actor_id),
      actor_name: row.actor_name == null ? null : asString(row.actor_name),
      operation,
      dataset: asString(row.dataset),
      category: asString(row.category),
      action: asString(row.action),
      status: asString(row.status) || "ok",
      severity: asString(row.severity) || "info",
      reason: row.reason == null ? null : asString(row.reason),
      details,
      mcp_id: toNumberOrNull(row.mcp_id),
      mcp_name: row.mcp_name == null ? null : asString(row.mcp_name),
      tool: row.tool == null ? null : asString(row.tool),
      object_type: asString(row.object_type),
      object_id: row.object_id == null ? null : asString(row.object_id),
      object_name: row.object_name == null ? null : asString(row.object_name),
      duration_ms: toNumberOrNull(row.duration_ms),
      ip: row.ip == null ? null : asString(row.ip),
      user_agent: row.user_agent == null ? null : asString(row.user_agent),
      workspace_id: workspaceId != null && Number.isFinite(workspaceId) ? workspaceId : null,
      summary: asString(row.summary) || `${actorType}: ${operation.replace(/_/g, " ")}`,
    };
  });
}

function toNumberOrNull(value: unknown): number | null {
  if (value == null || value === "") return null;
  const num = Number(value);
  return Number.isFinite(num) ? num : null;
}
