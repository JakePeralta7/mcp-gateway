export class ApiError extends Error {
  status: number;
  detail: string;
  /** Raw structured detail when the API returns an object (e.g. catalog blockers). */
  data?: unknown;
  /**
   * Original failure behind a client-side (status 0) error: the fetch
   * rejection for network failures, or the AbortError when the request
   * timed out. Undefined for HTTP responses and for plain ApiErrors.
   */
  declare cause?: unknown;

  constructor(status: number, detail: string, data?: unknown, cause?: unknown) {
    super(detail);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
    this.data = data;
    if (cause !== undefined) {
      this.cause = cause;
    }
  }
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

export async function apiFetch<T>(path: string, init?: RequestInit): Promise<T> {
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
      let detail = `http_${resp.status}`;
      let data: unknown;
      if (typeof body === "object" && body !== null && "detail" in body) {
        data = (body as { detail: unknown }).detail;
        detail = typeof data === "string" ? data : JSON.stringify(data);
      }
      throw new ApiError(resp.status, detail, data);
    }

    return body as T;
  } finally {
    clearTimeout(timeoutId);
    callerSignal?.removeEventListener("abort", abortFromCaller);
  }
}
