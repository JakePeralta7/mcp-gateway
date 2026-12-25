import { TimeoutError } from "@jakeperalta7/ui-components/lib/http";
import { type FormattedApiError, formatApiError as formatSharedApiError } from "@ui/ui/ErrorState";
import { ApiError } from "./client";

export type { FormattedApiError };

export function errorDetail(err: unknown): string {
  // Shared ApiError's message is the readable envelope detail (legacy detail,
  // title, message or text), so it replaces the old app-local detail field.
  if (err instanceof ApiError) return err.message;
  if (err instanceof Error && "detail" in err) {
    const detail = (err as { detail: unknown }).detail;
    if (typeof detail === "string") return detail;
  }
  if (err instanceof Error) return err.message;
  return String(err);
}

const TECHNICAL_DETAIL =
  /network_error|timeout_error|http_\d{3}|traceback|valueerror|validationerror|pydantic|^\s*raise\s|mcpk_|eyJ/i;

/** Map API failures to an actionable primary message plus optional detail. */
export function formatApiError(err: unknown): FormattedApiError {
  const status = err instanceof ApiError ? err.status : 0;
  if (status === 0) {
    // Gateway-specific network fallback: the shared formatter keeps the raw
    // message for generic errors, which is not actionable on these screens.
    const raw = errorDetail(err);
    const timedOut =
      err instanceof TimeoutError || (err instanceof ApiError && err.code === "timeout_error");
    const message = timedOut
      ? "Request timed out. Try again."
      : "Network unavailable. Check your connection and try again.";
    return {
      message,
      detail: TECHNICAL_DETAIL.test(raw) || raw === message ? undefined : raw.slice(0, 400),
    };
  }
  return formatSharedApiError(err);
}

export function isConflict(err: unknown): boolean {
  return err instanceof ApiError && err.status === 409;
}

export function isNotFound(err: unknown): boolean {
  return err instanceof ApiError && err.status === 404;
}
