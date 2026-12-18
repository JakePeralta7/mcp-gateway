import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import {
  API_FETCH_TIMEOUT_MS,
  ApiError,
  apiFetch,
  CSRF_HEADER,
  readCsrfToken,
  shouldRetryQuery,
} from "./client";
import { createQueryClient } from "./query-client";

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

// Headers resolve immediately; the body read stays pending until the signal
// aborts, rejecting with the signal reason like a real response body stream.
function responseWithPendingBody(init?: RequestInit): Response {
  const signal = init?.signal;
  return {
    status: 200,
    ok: true,
    text: () =>
      new Promise<string>((_resolve, reject) => {
        if (!signal) return;
        if (signal.aborted) {
          reject(signal.reason);
          return;
        }
        signal.addEventListener("abort", () => reject(signal.reason), { once: true });
      }),
  } as unknown as Response;
}

beforeEach(() => {
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("apiFetch", () => {
  test("resolves the parsed body and passes a composed internal signal", async () => {
    const caller = new AbortController();
    let internalSignal: AbortSignal | undefined;
    fetchMock.mockImplementation((_url: string, init?: RequestInit) => {
      internalSignal = init?.signal ?? undefined;
      return Promise.resolve(fakeResponse(200, JSON.stringify({ ok: true })));
    });

    await expect(apiFetch<{ ok: boolean }>("/api/me", { signal: caller.signal })).resolves.toEqual({
      ok: true,
    });
    expect(internalSignal).toBeInstanceOf(AbortSignal);
    expect(internalSignal).not.toBe(caller.signal);
    expect(internalSignal?.aborted).toBe(false);
  });

  test("network failure preserves status 0/detail contract and attaches the cause", async () => {
    const failure = new TypeError("Failed to fetch");
    fetchMock.mockRejectedValue(failure);

    const error = await apiFetch("/api/me").catch((caught: unknown) => caught);
    expect(error).toBeInstanceOf(ApiError);
    const apiError = error as ApiError;
    expect(apiError.status).toBe(0);
    expect(apiError.detail).toBe("network_error");
    expect(apiError.cause).toBe(failure);
  });

  test("HTTP errors keep their status/detail mapping with no cause", async () => {
    fetchMock.mockResolvedValue(fakeResponse(404, JSON.stringify({ detail: "missing_thing" })));

    const error = await apiFetch("/api/me").catch((caught: unknown) => caught);
    expect(error).toBeInstanceOf(ApiError);
    const apiError = error as ApiError;
    expect(apiError.status).toBe(404);
    expect(apiError.detail).toBe("missing_thing");
    expect(apiError.cause).toBeUndefined();
  });

  test("forwards caller aborts to the internal signal and rethrows the reason", async () => {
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

  test("times out after 30s as a distinguishable timeout_error with the abort as cause", async () => {
    vi.useFakeTimers();
    fetchMock.mockImplementation((_url: string, init?: RequestInit) => pendingUntilAbort(init));

    const captured = apiFetch("/api/me").catch((caught: unknown) => caught);
    await vi.advanceTimersByTimeAsync(API_FETCH_TIMEOUT_MS);
    const error = await captured;

    expect(API_FETCH_TIMEOUT_MS).toBe(30_000);
    expect(error).toBeInstanceOf(ApiError);
    const apiError = error as ApiError;
    expect(apiError.status).toBe(0);
    expect(apiError.detail).toBe("timeout_error");
    expect((apiError.cause as { name?: unknown })?.name).toBe("AbortError");
  });

  test("timeout during body read is classified as timeout_error, not a raw abort", async () => {
    vi.useFakeTimers();
    fetchMock.mockImplementation((_url: string, init?: RequestInit) =>
      Promise.resolve(responseWithPendingBody(init)),
    );

    const captured = apiFetch("/api/me").catch((caught: unknown) => caught);
    // Let the headers settle and the body read start before time advances.
    await vi.advanceTimersByTimeAsync(0);
    await vi.advanceTimersByTimeAsync(API_FETCH_TIMEOUT_MS);
    const error = await captured;

    expect(error).toBeInstanceOf(ApiError);
    const apiError = error as ApiError;
    expect(apiError.status).toBe(0);
    expect(apiError.detail).toBe("timeout_error");
    expect((apiError.cause as { name?: unknown })?.name).toBe("AbortError");
  });

  test("network failure during body read is classified as network_error with cause", async () => {
    const failure = new TypeError("body stream failed");
    fetchMock.mockResolvedValue({
      status: 200,
      ok: true,
      text: () => Promise.reject(failure),
    } as unknown as Response);

    const error = await apiFetch("/api/me").catch((caught: unknown) => caught);
    expect(error).toBeInstanceOf(ApiError);
    const apiError = error as ApiError;
    expect(apiError.status).toBe(0);
    expect(apiError.detail).toBe("network_error");
    expect(apiError.cause).toBe(failure);
  });

  test("caller abort during body read rethrows the caller reason", async () => {
    const caller = new AbortController();
    fetchMock.mockImplementation((_url: string, init?: RequestInit) =>
      Promise.resolve(responseWithPendingBody(init)),
    );

    const reason = new Error("cancelled while reading body");
    const request = apiFetch("/api/me", { signal: caller.signal });
    // Let the headers settle and the body read start before aborting.
    await new Promise<void>((resolve) => {
      setTimeout(() => resolve(), 0);
    });
    caller.abort(reason);

    await expect(request).rejects.toBe(reason);
  });
});

describe("apiFetch canonical error envelope", () => {
  test("carries code, request id and structured field errors", async () => {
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
    // Legacy detail stays the primary message/data during migration.
    expect(Array.isArray(apiError.data)).toBe(true);
    expect(apiError.detail).toBe(JSON.stringify(apiError.data));
    expect(apiError.code).toBe("validation_error");
    expect(apiError.requestId).toBe("req-42");
    expect(apiError.errors).toEqual([{ field: "body.name", code: "missing", detail: "Required" }]);
  });

  test("falls back to the canonical title and the x-request-id header", async () => {
    fetchMock.mockResolvedValue(
      fakeResponse(
        503,
        JSON.stringify({ title: "Service Unavailable", code: "service_unavailable" }),
        { "x-request-id": "hdr-7" },
      ),
    );

    const error = await apiFetch("/api/admin/mcps").catch((caught: unknown) => caught);
    const apiError = error as ApiError;
    expect(apiError.detail).toBe("Service Unavailable");
    expect(apiError.code).toBe("service_unavailable");
    expect(apiError.requestId).toBe("hdr-7");
    expect(apiError.data).toBeUndefined();
  });

  test("keeps legacy detail-only bodies working", async () => {
    fetchMock.mockResolvedValue(fakeResponse(409, JSON.stringify({ detail: "revision_conflict" })));

    const error = await apiFetch("/api/admin/config").catch((caught: unknown) => caught);
    const apiError = error as ApiError;
    expect(apiError.status).toBe(409);
    expect(apiError.detail).toBe("revision_conflict");
    expect(apiError.data).toBe("revision_conflict");
    expect(apiError.code).toBeUndefined();
    expect(apiError.errors).toBeUndefined();
    expect(apiError.requestId).toBeUndefined();
  });

  test("maps a legacy message body to detail/data and keeps its code", async () => {
    fetchMock.mockResolvedValue(
      fakeResponse(400, JSON.stringify({ message: "bad request payload", code: "bad_request" })),
    );

    const error = await apiFetch("/api/admin/config").catch((caught: unknown) => caught);
    const apiError = error as ApiError;
    expect(apiError.status).toBe(400);
    expect(apiError.detail).toBe("bad request payload");
    expect(apiError.data).toBe("bad request payload");
    expect(apiError.code).toBe("bad_request");
  });

  test("keeps a bare fields map under data.fields for the form fallback", async () => {
    const fields = { name: ["Taken"] };
    fetchMock.mockResolvedValue(fakeResponse(422, JSON.stringify({ fields })));

    const error = await apiFetch("/api/admin/policies", { method: "POST" }).catch(
      (caught: unknown) => caught,
    );
    const apiError = error as ApiError;
    expect(apiError.data).toEqual({ fields });
    expect((apiError.data as { fields: Record<string, string[]> }).fields).toEqual(fields);
  });

  test("maps a non-JSON text body to detail and data", async () => {
    fetchMock.mockResolvedValue(fakeResponse(502, "upstream exploded"));

    const error = await apiFetch("/api/admin/mcps").catch((caught: unknown) => caught);
    const apiError = error as ApiError;
    expect(apiError.status).toBe(502);
    expect(apiError.detail).toBe("upstream exploded");
    expect(apiError.data).toBe("upstream exploded");
  });
});

describe("apiFetch CSRF header (D6)", () => {
  function clearCsrfCookie() {
    // biome-ignore lint/suspicious/noDocumentCookie: tests need the real cookie jar
    document.cookie = "mcp_csrf=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/";
  }

  function sentHeaders(): Headers {
    const init = fetchMock.mock.calls.at(-1)?.[1] as RequestInit;
    return init.headers as Headers;
  }

  beforeEach(() => {
    clearCsrfCookie();
  });

  afterEach(() => {
    clearCsrfCookie();
  });

  test("mutating requests echo the mcp_csrf cookie as X-CSRF-Token", async () => {
    // biome-ignore lint/suspicious/noDocumentCookie: tests need the real cookie jar
    document.cookie = "mcp_csrf=tok-123";
    fetchMock.mockResolvedValue(fakeResponse(200, JSON.stringify({ ok: true })));
    expect(readCsrfToken()).toBe("tok-123");

    await apiFetch("/api/admin/mcps", { method: "POST", body: "{}" });
    expect(sentHeaders().get(CSRF_HEADER)).toBe("tok-123");
    expect(sentHeaders().get("Content-Type")).toBe("application/json");
  });

  test("safe methods do not attach the CSRF header", async () => {
    // biome-ignore lint/suspicious/noDocumentCookie: tests need the real cookie jar
    document.cookie = "mcp_csrf=tok-123";
    fetchMock.mockResolvedValue(fakeResponse(200, JSON.stringify({ ok: true })));

    await apiFetch("/api/me");
    expect(sentHeaders().has(CSRF_HEADER)).toBe(false);
  });

  test("no CSRF cookie means no header (and readCsrfToken is null)", async () => {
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

  test("a 403 csrf_invalid surfaces as an ApiError with no retry", async () => {
    fetchMock.mockResolvedValue(fakeResponse(403, JSON.stringify({ detail: "csrf_invalid" })));

    const error = await apiFetch("/api/admin/mcps", { method: "POST" }).catch(
      (caught: unknown) => caught,
    );
    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).status).toBe(403);
    expect((error as ApiError).detail).toBe("csrf_invalid");
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});

describe("shouldRetryQuery", () => {
  test("never retries 4xx ApiErrors", () => {
    for (const status of [400, 401, 403, 404, 409, 422, 499]) {
      expect(shouldRetryQuery(0, new ApiError(status, "client_error"))).toBe(false);
    }
  });

  test("retries transient failures at most twice", () => {
    const transient: Array<[string, Error]> = [
      ["5xx ApiError", new ApiError(500, "server_error")],
      ["network ApiError", new ApiError(0, "network_error")],
      ["timeout ApiError", new ApiError(0, "timeout_error")],
      ["plain Error", new Error("boom")],
    ];
    for (const [label, error] of transient) {
      expect(shouldRetryQuery(0, error), label).toBe(true);
      expect(shouldRetryQuery(1, error), label).toBe(true);
      expect(shouldRetryQuery(2, error), label).toBe(false);
    }
  });
});

describe("createQueryClient defaults", () => {
  test("queries use shouldRetryQuery, mutations never retry", () => {
    const defaults = createQueryClient().getDefaultOptions();
    expect(defaults.queries?.retry).toBe(shouldRetryQuery);
    expect(defaults.queries?.refetchOnWindowFocus).toBe(false);
    expect(defaults.mutations?.retry).toBe(false);
  });
});
