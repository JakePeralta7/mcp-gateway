import { describe, expectTypeOf, it } from "vitest";
import type { ApiPath } from "./paths";

describe("ApiPath", () => {
  it("accepts documented concrete paths", () => {
    expectTypeOf<"/api/me">().toExtend<ApiPath>();
    expectTypeOf<`/api/admin/mcps/${number}`>().toExtend<ApiPath>();
    expectTypeOf<`/api/admin/audit?${string}`>().toExtend<ApiPath>();
  });

  it("rejects paths outside the documented surface", () => {
    // @ts-expect-error - not a documented route
    expectTypeOf<"/api/not-a-route">().toExtend<ApiPath>();
    // @ts-expect-error - a documented route with an extra segment
    expectTypeOf<"/api/me/extra">().toExtend<ApiPath>();
  });
});
