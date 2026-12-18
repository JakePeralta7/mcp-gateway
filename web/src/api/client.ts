import type { ApiPath } from "./paths";
import type { ErrorEnvelope, FieldError } from "./types";

/** Optional canonical-envelope metadata carried alongside the legacy detail. */
export interface ApiErrorMeta {
  /** Stable machine-readable code (`validation_error`, `not_found`, ...). */
  code?: string;
  /** Canonical field-level errors from `ErrorEnvelope.errors`. */
  errors?: FieldError[];
  /** Request correlation id (body `request_id` or `x-request-id` header). */
  requestId?: string;
}

export class ApiError extends Error {
  status: number;
  detail: string;
  /** Raw structured detail when the API returns an object (e.g. catalog blockers). */
  data?: unknown;
  /** Stable machine-readable error code from the canonical envelope. */
  code?: string;
  /** Canonical field-level errors (RFC 9457-style `errors` array). */
  errors?: FieldError[];
  /** Request correlation id echoed by the server when available. */
  requestId?: string;
  /**
   * Original failure behind a client-side (status 0) error: the fetch
   * rejection for network failures, or the AbortError when the request
   * timed out. Undefined for HTTP responses and for plain ApiErrors.
   */
  declare cause?: unknown;

  constructor(
    status: number,
    detail: string,
    data?: unknown,
    cause?: unknown,
    meta?: ApiErrorMeta,
  ) {
    super(detail);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
    this.data = data;
    this.code = meta?.code;
    this.errors = meta?.errors;
    this.requestId = meta?.requestId;
    if (cause !== undefined) {
      this.cause = cause;
    }
  }
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return typeof value === "object" && value !== null && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

function parseEnvelope(body: unknown): Partial<ErrorEnvelope> {
  const record = asRecord(body);
  return (record ?? {}) as unknown as Partial<ErrorEnvelope>;
}

/**
 * Historical error payloads accepted during migration, in precedence order:
 * `detail`, `message`, a bare `fields` map (wrapped so `data.fields` keeps
 * working), or a non-JSON text body. Canonical fields are read separately.
 */
function legacyErrorPayload(body: unknown): unknown {
  if (typeof body === "string") return body;
  const record = asRecord(body);
  if (!record) return undefined;
  if ("detail" in record) return record.detail;
  if ("message" in record) return record.message;
  if ("fields" in record) return { fields: record.fields };
  return undefined;
}

function parseFieldErrors(value: unknown): FieldError[] | undefined {
  if (!Array.isArray(value)) return undefined;
  const errors = value.filter((item): item is FieldError => {
    const record = asRecord(item);
    return (
      record !== null &&
      typeof record.field === "string" &&
      typeof record.code === "string" &&
      typeof record.detail === "string"
    );
  });
  return errors.length > 0 ? errors : undefined;
}

/** Per-request fetch timeout: no admin-API call may hang past this. */
export const API_FETCH_TIMEOUT_MS = 30_000;

/**
 * Query retry policy (harmonized with Dispatch): deterministic 4xx client
 * errors are never retried; transient failures (5xx responses and status-0
 * network/timeout ApiErrors, plus non-ApiError throws) retry at most twice.
 * TanStack passes the count of failures so far, starting at 0.
 */
export function shouldRetryQuery(failureCount: number, error: Error): boolean {
  if (error instanceof ApiError && error.status >= 400 && error.status < 500) return false;
  return failureCount < 2;
}

const API_BASE = import.meta.env.VITE_API_BASE ?? "";

/** Signed double-submit CSRF (D6): mutating cookie-authenticated calls echo
 * the `mcp_csrf` cookie (set at login/bootstrap/OIDC completion) as the
 * `X-CSRF-Token` header. A 403 `csrf_invalid` surfaces as a normal ApiError
 * -- deliberately no silent retry; the server mints a fresh cookie on that
 * response, so the next user-initiated call can succeed. */
export const CSRF_COOKIE = "mcp_csrf";
export const CSRF_HEADER = "X-CSRF-Token";

const MUTATING_METHODS = new Set(["POST", "PUT", "PATCH", "DELETE"]);

/** The current CSRF cookie value, or null when absent (e.g. pre-login). */
export function readCsrfToken(): string | null {
  if (typeof document === "undefined") return null;
  const match = document.cookie.match(new RegExp(`(?:^|; )${CSRF_COOKIE}=([^;]*)`));
  return match ? decodeURIComponent(match[1]) : null;
}

export async function apiFetch<T>(path: ApiPath, init?: RequestInit): Promise<T> {
  const callerSignal = init?.signal ?? undefined;
  const controller = new AbortController();
  const abortFromCaller = () => controller.abort(callerSignal?.reason);
  if (callerSignal?.aborted) {
    controller.abort(callerSignal.reason);
  } else {
    callerSignal?.addEventListener("abort", abortFromCaller, { once: true });
  }
  let timedOut = false;
  const timeoutId = setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, API_FETCH_TIMEOUT_MS);

  // One classification for failures at either stage (fetch settlement or
  // body read while the timer is still armed): timeouts and network
  // failures become status-0 ApiErrors carrying the original error as
  // cause; caller cancellations rethrow the caller's reason unchanged.
  function throwClassified(error: unknown): never {
    if (timedOut) {
      throw new ApiError(0, "timeout_error", undefined, error);
    }
    if (callerSignal?.aborted) {
      throw error;
    }
    throw new ApiError(0, "network_error", undefined, error);
  }

  const method = (init?.method ?? "GET").toUpperCase();
  const headers = new Headers(init?.headers);
  if (!headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  if (MUTATING_METHODS.has(method) && !headers.has(CSRF_HEADER)) {
    const csrfToken = readCsrfToken();
    if (csrfToken) {
      headers.set(CSRF_HEADER, csrfToken);
    }
  }

  try {
    let resp: Response;
    try {
      resp = await fetch(`${API_BASE}${path}`, {
        credentials: "include",
        ...init,
        headers,
        signal: controller.signal,
      });
    } catch (error) {
      throwClassified(error);
    }

    if (resp.status === 204) {
      return undefined as T;
    }

    let body: unknown = null;
    let text: string;
    try {
      text = await resp.text();
    } catch (error) {
      throwClassified(error);
    }
    if (text) {
      try {
        body = JSON.parse(text);
      } catch {
        body = text;
      }
    }

    if (!resp.ok) {
      // Canonical envelope first (RFC 9457-style fields), then the legacy
      // shapes accepted during migration: `detail` string/object/list, a bare
      // `fields` map, or plain text.
      const envelope = parseEnvelope(body);
      const legacyPayload = legacyErrorPayload(body);
      let detail = `http_${resp.status}`;
      let data: unknown;
      if (legacyPayload !== undefined) {
        data = legacyPayload;
        detail = typeof legacyPayload === "string" ? legacyPayload : JSON.stringify(legacyPayload);
      } else if (typeof envelope.title === "string" && envelope.title) {
        detail = envelope.title;
      }
      const detailRecord = asRecord(data);
      const code =
        (typeof envelope.code === "string" ? envelope.code : undefined) ??
        (detailRecord && typeof detailRecord.code === "string" ? detailRecord.code : undefined);
      const errors = parseFieldErrors(envelope.errors);
      const requestId =
        (typeof envelope.request_id === "string" && envelope.request_id) ||
        resp.headers?.get?.("x-request-id") ||
        undefined;
      throw new ApiError(resp.status, detail, data, undefined, { code, errors, requestId });
    }

    return body as T;
  } finally {
    clearTimeout(timeoutId);
    callerSignal?.removeEventListener("abort", abortFromCaller);
  }
}
