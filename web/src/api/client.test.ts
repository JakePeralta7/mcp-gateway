import { ApiError, TimeoutError } from "@jakeperalta7/ui-components/lib/http";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import { API_FETCH_TIMEOUT_MS, apiFetch, CSRF_HEADER, readCsrfToken } from "./client";

const fetchMock = vi.fn();

function fakeResponse(
  status: number,
  body: string,
  headers: Record<string, string> = {},
): Response {
  return {
    status,
    ok: status >= 200 && status < 300,
    text: () => Promise.resolve(body),
    headers: new Headers(headers),
  } as unknown as Response;
}

// A fetch that never settles until its signal aborts, rejecting with the
// signal reason exactly like the platform fetch does.
function pendingUntilAbort(init?: RequestInit): Promise<Response> {
  return new Promise<Response>((_resolve, reject) => {
    const signal = init?.signal;
    if (!signal) return;
    if (signal.aborted) {
      reject(signal.reason);
      return;
    }
    signal.addEventListener("abort", () => reject(signal.reason), { once: true });
  });
}

function sentInit(): RequestInit {
  return fetchMock.mock.calls.at(-1)?.[1] as RequestInit;
}

function sentHeaders(): Headers {
  return sentInit().headers as Headers;
}

function clearCsrfCookie() {
  // biome-ignore lint/suspicious/noDocumentCookie: tests need the real cookie jar
  document.cookie = "mcp_csrf=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/";
}

beforeEach(() => {
  vi.stubGlobal("fetch", fetchMock);
  clearCsrfCookie();
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
  clearCsrfCookie();
});

describe("apiFetch (shared fetchJson transport)", () => {
  test("resolves the parsed JSON body and sends cookie credentials", async () => {
    fetchMock.mockResolvedValue(fakeResponse(200, JSON.stringify({ ok: true })));

    await expect(apiFetch<{ ok: boolean }>("/api/me")).resolves.toEqual({ ok: true });
    expect(sentInit().credentials).toBe("include");
    expect(sentHeaders().get("Content-Type")).toBe("application/json");
  });

  test("returns undefined for a 204 No Content response", async () => {
    fetchMock.mockResolvedValue(fakeResponse(204, ""));

    await expect(apiFetch("/api/admin/mcps/1", { method: "DELETE" })).resolves.toBeUndefined();
  });

  test("returns a non-JSON success body as raw text", async () => {
    fetchMock.mockResolvedValue(fakeResponse(200, "plain text"));

    await expect(apiFetch<string>("/api/health")).resolves.toBe("plain text");
  });

  test("times out after 30s with TimeoutError", async () => {
    vi.useFakeTimers();
    fetchMock.mockImplementation((_url: string, init?: RequestInit) => pendingUntilAbort(init));

    const captured = apiFetch("/api/me").catch((caught: unknown) => caught);
    await vi.advanceTimersByTimeAsync(API_FETCH_TIMEOUT_MS);
    const error = await captured;

    expect(API_FETCH_TIMEOUT_MS).toBe(30_000);
    expect(error).toBeInstanceOf(TimeoutError);
    expect((error as TimeoutError).timeoutMs).toBe(API_FETCH_TIMEOUT_MS);
  });

  test("forwards caller aborts and rethrows the caller reason unchanged", async () => {
    const caller = new AbortController();
    let internalSignal: AbortSignal | undefined;
    fetchMock.mockImplementation((_url: string, init?: RequestInit) => {
      internalSignal = init?.signal ?? undefined;
      return pendingUntilAbort(init);
    });

    const reason = new Error("cancelled by caller");
    const request = apiFetch("/api/me", { signal: caller.signal });
    caller.abort(reason);

    await expect(request).rejects.toBe(reason);
    expect(internalSignal).toBeInstanceOf(AbortSignal);
    expect(internalSignal).not.toBe(caller.signal);
    expect(internalSignal?.aborted).toBe(true);
  });

  test("an already-aborted caller signal rejects with its reason", async () => {
    const caller = new AbortController();
    const reason = new Error("already cancelled");
    caller.abort(reason);
    fetchMock.mockImplementation((_url: string, init?: RequestInit) => pendingUntilAbort(init));

    await expect(apiFetch("/api/me", { signal: caller.signal })).rejects.toBe(reason);
  });

  test("network failure becomes ApiError with status 0 and network_error code", async () => {
    fetchMock.mockRejectedValue(new TypeError("Failed to fetch"));

    const error = await apiFetch("/api/me").catch((caught: unknown) => caught);
    expect(error).toBeInstanceOf(ApiError);
    const apiError = error as ApiError;
    expect(apiError.status).toBe(0);
    expect(apiError.code).toBe("network_error");
    expect(apiError.message).toBe("Failed to fetch");
  });
});

describe("apiFetch error normalization (shared ApiError)", () => {
  test("canonical envelope populates status, code, message, errors, fields and request id", async () => {
    fetchMock.mockResolvedValue(
      fakeResponse(
        422,
        JSON.stringify({
          type: "about:blank",
          title: "Unprocessable Entity",
          status: 422,
          detail: [{ loc: ["body", "name"], msg: "Required", type: "missing" }],
          instance: "/api/admin/policies",
          code: "validation_error",
          request_id: "req-42",
          errors: [{ field: "body.name", code: "missing", detail: "Required" }],
        }),
      ),
    );

    const error = await apiFetch("/api/admin/policies", { method: "POST" }).catch(
      (caught: unknown) => caught,
    );
    expect(error).toBeInstanceOf(ApiError);
    const apiError = error as ApiError;
    expect(apiError.status).toBe(422);
    expect(apiError.code).toBe("validation_error");
    expect(apiError.message).toBe("Unprocessable Entity");
    expect(apiError.title).toBe("Unprocessable Entity");
    expect(apiError.errors).toEqual([{ field: "body.name", code: "missing", detail: "Required" }]);
    expect(apiError.fields).toEqual({ "body.name": ["Required"] });
    expect(apiError.requestId).toBe("req-42");
  });

  test("falls back to the x-request-id header", async () => {
    fetchMock.mockResolvedValue(
      fakeResponse(
        503,
        JSON.stringify({ title: "Service Unavailable", code: "service_unavailable" }),
        { "x-request-id": "hdr-7" },
      ),
    );

    const error = await apiFetch("/api/admin/mcps").catch((caught: unknown) => caught);
    const apiError = error as ApiError;
    expect(apiError.message).toBe("Service Unavailable");
    expect(apiError.code).toBe("service_unavailable");
    expect(apiError.requestId).toBe("hdr-7");
  });

  test("keeps legacy detail-only bodies working", async () => {
    fetchMock.mockResolvedValue(fakeResponse(409, JSON.stringify({ detail: "revision_conflict" })));

    const error = await apiFetch("/api/admin/config").catch((caught: unknown) => caught);
    const apiError = error as ApiError;
    expect(apiError.status).toBe(409);
    expect(apiError.message).toBe("revision_conflict");
    expect(apiError.detail).toBe("revision_conflict");
    expect(apiError.code).toBe("http_409");
  });

  test("maps a legacy message body and keeps its code", async () => {
    fetchMock.mockResolvedValue(
      fakeResponse(400, JSON.stringify({ message: "bad request payload", code: "bad_request" })),
    );

    const error = await apiFetch("/api/admin/config").catch((caught: unknown) => caught);
    const apiError = error as ApiError;
    expect(apiError.status).toBe(400);
    expect(apiError.message).toBe("bad request payload");
    expect(apiError.code).toBe("bad_request");
  });

  test("normalizes a bare fields map for the form fallback", async () => {
    fetchMock.mockResolvedValue(fakeResponse(422, JSON.stringify({ fields: { name: ["Taken"] } })));

    const error = await apiFetch("/api/admin/policies", { method: "POST" }).catch(
      (caught: unknown) => caught,
    );
    const apiError = error as ApiError;
    expect(apiError.fields).toEqual({ name: ["Taken"] });
    expect(apiError.errors).toEqual([{ field: "name", code: "invalid", detail: "Taken" }]);
  });

  test("maps a non-JSON text body to the error message", async () => {
    fetchMock.mockResolvedValue(fakeResponse(502, "upstream exploded"));

    const error = await apiFetch("/api/admin/mcps").catch((caught: unknown) => caught);
    const apiError = error as ApiError;
    expect(apiError.status).toBe(502);
    expect(apiError.message).toBe("upstream exploded");
  });
});

describe("apiFetch CSRF policy", () => {
  test("mutating requests echo the mcp_csrf cookie as X-CSRF-Token", async () => {
    // biome-ignore lint/suspicious/noDocumentCookie: tests need the real cookie jar
    document.cookie = "mcp_csrf=tok-123";
    fetchMock.mockResolvedValue(fakeResponse(200, JSON.stringify({ ok: true })));
    expect(readCsrfToken()).toBe("tok-123");

    await apiFetch("/api/admin/mcps", { method: "POST", body: "{}" });
    expect(sentHeaders().get(CSRF_HEADER)).toBe("tok-123");
  });

  test("safe methods do not attach the CSRF header", async () => {
    // biome-ignore lint/suspicious/noDocumentCookie: tests need the real cookie jar
    document.cookie = "mcp_csrf=tok-123";
    fetchMock.mockResolvedValue(fakeResponse(200, JSON.stringify({ ok: true })));

    await apiFetch("/api/me");
    expect(sentHeaders().has(CSRF_HEADER)).toBe(false);
  });

  test("no CSRF cookie means no header and readCsrfToken is null", async () => {
    fetchMock.mockResolvedValue(fakeResponse(200, JSON.stringify({ ok: true })));
    expect(readCsrfToken()).toBeNull();

    await apiFetch("/api/admin/mcps", { method: "DELETE" });
    expect(sentHeaders().has(CSRF_HEADER)).toBe(false);
  });

  test("a caller-provided CSRF header wins over the cookie", async () => {
    // biome-ignore lint/suspicious/noDocumentCookie: tests need the real cookie jar
    document.cookie = "mcp_csrf=cookie-tok";
    fetchMock.mockResolvedValue(fakeResponse(200, JSON.stringify({ ok: true })));

    await apiFetch("/api/admin/mcps", {
      method: "POST",
      headers: { [CSRF_HEADER]: "caller-tok" },
    });
    expect(sentHeaders().get(CSRF_HEADER)).toBe("caller-tok");
  });

  test("retries exactly once on a csrf_invalid 403 with the refreshed cookie", async () => {
    // biome-ignore lint/suspicious/noDocumentCookie: tests need the real cookie jar
    document.cookie = "mcp_csrf=stale-token";
    fetchMock
      .mockImplementationOnce(() => {
        // The 403 response mints a fresh cookie in the browser.
        // biome-ignore lint/suspicious/noDocumentCookie: tests need the real cookie jar
        document.cookie = "mcp_csrf=fresh-token";
        return Promise.resolve(fakeResponse(403, JSON.stringify({ detail: "csrf_invalid" })));
      })
      .mockResolvedValueOnce(fakeResponse(200, JSON.stringify({ ok: true })));

    await expect(apiFetch("/api/admin/mcps", { method: "POST", body: "{}" })).resolves.toEqual({
      ok: true,
    });
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(sentHeaders().get(CSRF_HEADER)).toBe("fresh-token");
  });

  test("surfaces a second csrf_invalid 403 as an ApiError after exactly one retry", async () => {
    // biome-ignore lint/suspicious/noDocumentCookie: tests need the real cookie jar
    document.cookie = "mcp_csrf=tok-123";
    fetchMock.mockResolvedValue(fakeResponse(403, JSON.stringify({ detail: "csrf_invalid" })));

    const error = await apiFetch("/api/admin/mcps", { method: "POST" }).catch(
      (caught: unknown) => caught,
    );
    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).status).toBe(403);
    expect((error as ApiError).message).toBe("csrf_invalid");
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });
});
