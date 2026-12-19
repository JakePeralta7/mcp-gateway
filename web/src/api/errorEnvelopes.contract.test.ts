import { parseApiErrorBody } from "@jakeperalta7/ui-components/lib/http";
import { describe, expect, it } from "vitest";
import contract from "../test/error-envelopes.contract.json";

type ContractEnvelope = {
  status: number;
  title: string;
  detail: string;
  request_id: string;
  errors?: { field: string; code: string; detail: string }[];
};

/**
 * The same canonical 400/401/403/404/409/422 table every host ships. This
 * asserts passthrough through the shared parser only; host-specific message
 * policy stays in the host's own error tests.
 */
describe("shared canonical error-envelope contract table", () => {
  for (const [key, raw] of Object.entries(contract as Record<string, ContractEnvelope>)) {
    it(`parses the ${key} envelope through the shared parser`, () => {
      const error = parseApiErrorBody(raw, { status: Number(key) });
      expect(error.status).toBe(Number(key));
      expect(error.status).toBe(raw.status);
      expect(error.title).toBe(raw.title);
      expect(error.detail).toBe(raw.detail);
      expect(error.requestId).toBe(raw.request_id);
      for (const expected of raw.errors ?? []) {
        expect(error.errors).toEqual(expect.arrayContaining([expect.objectContaining(expected)]));
      }
    });
  }
});
