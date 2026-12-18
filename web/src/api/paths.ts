/**
 * Compile-time link from the hand-written API client URLs to the generated
 * OpenAPI path templates.
 *
 * `schema.d.ts` is generated from the backend's exported OpenAPI and checked
 * by `pnpm check:api`, so `paths` is the authoritative route surface. The
 * client still builds URLs as template strings, but every `apiFetch` path is
 * now constrained to a concrete URL of a documented path: a renamed or
 * removed backend route fails `pnpm typecheck` instead of only failing at
 * runtime. This module is type-only - it emits no JavaScript.
 */
import type { paths } from "./schema";

/** Every path template the backend documents, e.g. `/api/shows/{show_id}`. */
export type OpenApiPath = keyof paths & string;

/**
 * One documented template turned into the concrete URL shape it can take:
 * every `{param}` placeholder becomes a runtime hole.
 */
type ConcretePath<P extends string> = P extends `${infer Head}{${string}}${infer Tail}`
  ? `${Head}${string}${ConcretePath<Tail>}`
  : P;

/**
 * A concrete same-origin URL for one documented path. The optional query
 * suffix is allowed because OpenAPI documents query parameters separately
 * from the path itself.
 */
export type ApiPath = {
  [P in OpenApiPath]: ConcretePath<P> | `${ConcretePath<P>}?${string}`;
}[OpenApiPath];
