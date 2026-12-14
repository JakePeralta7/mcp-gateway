import { HttpResponse, http } from "msw";
import { describe, expect, test } from "vitest";
import { server } from "../test/server";
import { me } from "./endpoints";
import type { SessionUserOut } from "./types";

/**
 * MSW exemplar (F8): drives the real client (`me()` -> `apiFetch`) with HTTP
 * intercepted at fetch, so the client's auth behaviour is exercised rather
 * than mocked away. Gateway auth is cookie-session based: the client sends
 * `credentials: "include"` and a JSON content type, and deliberately no
 * Authorization/token header (there is no bearer token in this client).
 */
describe("api client over MSW", () => {
  test("me() resolves the typed session user and sends cookie credentials", async () => {
    const payload: SessionUserOut = {
      id: 1,
      username: "admin",
      role: "admin",
      display_name: null,
      email: null,
      created_at: "2026-01-01T00:00:00Z",
      workspaces: [],
    };
    const captured: {
      method?: string;
      credentials?: string;
      contentType?: string | null;
      authorization?: string | null;
    } = {};
    server.use(
      http.get("/api/me", ({ request }) => {
        captured.method = request.method;
        captured.credentials = request.credentials;
        captured.contentType = request.headers.get("content-type");
        captured.authorization = request.headers.get("authorization");
        return HttpResponse.json(payload);
      }),
    );

    await expect(me()).resolves.toEqual(payload);
    expect(captured.method).toBe("GET");
    expect(captured.credentials).toBe("include");
    expect(captured.contentType).toBe("application/json");
    expect(captured.authorization).toBeNull();
  });
});
