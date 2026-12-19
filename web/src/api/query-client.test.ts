import { describe, expect, test } from "vitest";
import { ApiError } from "./client";
import { createQueryClient, shouldRetryQuery } from "./query-client";

describe("shouldRetryQuery (shared predicate)", () => {
  test("never retries 4xx ApiErrors", () => {
    for (const status of [400, 401, 403, 404, 409, 422, 499]) {
      expect(shouldRetryQuery(0, new ApiError({ status, message: "client_error" }))).toBe(false);
    }
  });

  test("retries transient failures at most twice", () => {
    const transient: Array<[string, Error]> = [
      ["5xx ApiError", new ApiError({ status: 500 })],
      ["network ApiError", new ApiError({ status: 0, code: "network_error" })],
      ["timeout ApiError", new ApiError({ status: 0, code: "timeout_error" })],
      ["plain Error", new Error("boom")],
    ];
    for (const [label, error] of transient) {
      expect(shouldRetryQuery(0, error), label).toBe(true);
      expect(shouldRetryQuery(1, error), label).toBe(true);
      expect(shouldRetryQuery(2, error), label).toBe(false);
    }
  });
});

describe("createQueryClient (shared defaults, no gateway override)", () => {
  test("applies the fleet defaults and no gcTime override", () => {
    const defaults = createQueryClient().getDefaultOptions();
    expect(defaults.queries?.retry).toBe(shouldRetryQuery);
    expect(defaults.queries?.staleTime).toBe(30_000);
    expect(defaults.queries?.refetchOnWindowFocus).toBe(false);
    expect(defaults.queries?.gcTime).toBeUndefined();
    expect(defaults.mutations?.retry).toBe(false);
  });
});
