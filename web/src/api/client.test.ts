import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import { API_FETCH_TIMEOUT_MS, ApiError, apiFetch, shouldRetryQuery } from "./client";
import { createQueryClient } from "./query-client";

const fetchMock = vi.fn();

function fakeResponse(status: number, body: string): Response {
  return {
    status,
    ok: status >= 200 && status < 300,
    text: () => Promise.resolve(body),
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
