import { setupServer } from "msw/node";

/**
 * Shared MSW server for HTTP-level tests (ecosystem seam, est. Task 9 in
 * Plogger/Ampy3, mirrored here): no default handlers. Tests register their
 * own via `server.use(http.get("/api/...", ...))`; `src/test/setup.ts`
 * owns the listen/reset/close lifecycle and fails on unhandled requests.
 * When several tests need the same endpoints, add handler factories in
 * `src/test/<domain>-api.ts` and `server.use(...)` them per test — do not
 * add defaults here.
 */
export const server = setupServer();
