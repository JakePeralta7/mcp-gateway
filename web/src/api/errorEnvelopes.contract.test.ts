import { parseApiErrorBody } from "@jakeperalta7/ui-components/lib/http";
import {
  type CanonicalErrorEnvelope,
  errorEnvelopeStatuses,
  errorEnvelopes,
} from "@jakeperalta7/ui-components/test/errorEnvelopes";
import { describe, expect, it } from "vitest";

/**
 * The same canonical 400/401/403/404/409/422 table every host ships, read from
 * the shared `@jakeperalta7/ui-components/test/errorEnvelopes` fixture. This
 * asserts passthrough through the shared parser only; host-specific message
 * policy stays in the host's own error tests. The local JSON copy under
 * `web/src/test` is backend-only (the Python contract test reads it).
 */
describe("shared canonical error-envelope contract table", () => {
  for (const key of errorEnvelopeStatuses) {
    const raw: CanonicalErrorEnvelope = errorEnvelopes[key];

    it(`parses the ${key} envelope through the shared parser`, () => {
      const error = parseApiErrorBody(raw, { status: Number(key) });

      expect(error.status).toBe(Number(key));
      expect(error.status).toBe(raw.status);
      expect(error.title).toBe(raw.title);
      expect(error.detail).toBe(raw.detail);
      expect(error.requestId).toBe(raw.request_id);
      expect(error.code).toBe(raw.code);

      for (const expected of raw.errors ?? []) {
        expect(error.errors).toEqual(expect.arrayContaining([expect.objectContaining(expected)]));
      }

      if (key === "422") {
        // Canonical validation failures carry the `errors` array, never the
        // legacy `fields` map; `ApiError.fields` is derived from `errors`.
        expect(raw).not.toHaveProperty("fields");
        expect(error.errors).toHaveLength(raw.errors?.length ?? 0);
        expect(error.fields).toEqual(
          Object.fromEntries((raw.errors ?? []).map((entry) => [entry.field, [entry.detail]])),
        );
      } else {
        expect(error.errors).toEqual([]);
        expect(error.fields).toEqual({});
      }
    });
  }
});
