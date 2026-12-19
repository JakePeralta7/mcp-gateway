import {
  ApiError,
  DEFAULT_TIMEOUT_MS,
  fetchJson,
  type RetryContext,
  type RetryDecision,
} from "@jakeperalta7/ui-components/lib/http";
import type { ApiPath } from "./paths";

/**
 * Compatibility re-export: HTTP and network failures now use the shared
 * `ApiError` from `@jakeperalta7/ui-components/lib/http` (one error class
 * for the fleet), so existing imports from `./client` keep working.
 */
export { ApiError };

/** Per-request fetch timeout: no admin-API call may hang past this. */
export const API_FETCH_TIMEOUT_MS = DEFAULT_TIMEOUT_MS;

const API_BASE = import.meta.env.VITE_API_BASE ?? "";

/** Signed double-submit CSRF (D6): mutating cookie-authenticated calls echo
 * the `mcp_csrf` cookie (set at login/bootstrap/OIDC completion) as the
 * `X-CSRF-Token` header. A 403 `csrf_invalid` carries a freshly minted
 * cookie, so the request is replayed exactly once with the refreshed header;
 * a second failure surfaces as a normal ApiError. */
export const CSRF_COOKIE = "mcp_csrf";
export const CSRF_HEADER = "X-CSRF-Token";
const CSRF_INVALID_CODE = "csrf_invalid";

const MUTATING_METHODS = new Set(["POST", "PUT", "PATCH", "DELETE"]);

/** The current CSRF cookie value, or null when absent (e.g. pre-login). */
export function readCsrfToken(): string | null {
  if (typeof document === "undefined") return null;
  const match = document.cookie.match(new RegExp(`(?:^|; )${CSRF_COOKIE}=([^;]*)`));
  return match ? decodeURIComponent(match[1]) : null;
}

function isCsrfInvalid(error: ApiError): boolean {
  if (error.status !== 403) return false;
  return [error.code, error.message, error.detail].some(
    (value) => typeof value === "string" && value.includes(CSRF_INVALID_CODE),
  );
}

/**
 * One-shot CSRF retry hook: replay a `csrf_invalid` 403 once with the
 * refreshed cookie as `X-CSRF-Token`. Anything else (or a missing cookie)
 * declines, leaving the original ApiError as the outcome.
 */
function retryCsrfOnce({ error, init }: RetryContext): RetryDecision {
  if (!isCsrfInvalid(error)) return false;
  const csrfToken = readCsrfToken();
  if (!csrfToken) return false;
  const headers = new Headers(init.headers);
  headers.set(CSRF_HEADER, csrfToken);
  return { ...init, headers };
}

/**
 * Typed gateway request over the shared `fetchJson` transport. The gateway
 * keeps only its own policy here: base URL, cookie credentials, JSON content
 * type, CSRF header/one-shot retry, and the 30s timeout. Timeout, caller
 * aborts, empty bodies, and error normalization are the shared layer's.
 */
export async function apiFetch<T>(path: ApiPath, init?: RequestInit): Promise<T> {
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

  const result = await fetchJson<T>(
    `${API_BASE}${path}`,
    { credentials: "include", ...init, headers },
    { timeoutMs: API_FETCH_TIMEOUT_MS, retry: retryCsrfOnce },
  );
  return result as T;
}
