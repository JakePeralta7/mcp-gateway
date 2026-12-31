import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import {
  applySkillSourceRevision,
  deleteSkillSource,
  rollbackSkillSource,
  rotateSkillSourceCredential,
  syncSkillSource,
} from "./endpoints";

const fetchMock = vi.fn();

function fakeResponse(body: unknown): Response {
  return {
    status: 200,
    ok: true,
    text: () => Promise.resolve(JSON.stringify(body)),
    headers: new Headers(),
  } as unknown as Response;
}

function sentUrl(): string {
  return fetchMock.mock.calls.at(-1)?.[0] as string;
}

function sentInit(): RequestInit {
  return fetchMock.mock.calls.at(-1)?.[1] as RequestInit;
}

beforeEach(() => {
  vi.stubGlobal("fetch", fetchMock);
  fetchMock.mockResolvedValue(fakeResponse({}));
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("git skill source client", () => {
  test("sync posts without an apply override by default", async () => {
    await syncSkillSource(7);
    expect(sentUrl()).toBe("/api/admin/skills/sources/7/sync");
    expect(sentInit().method).toBe("POST");
  });

  test("sync forwards an explicit apply override as a query param", async () => {
    await syncSkillSource(7, false);
    expect(sentUrl()).toBe("/api/admin/skills/sources/7/sync?apply=false");
  });

  test("apply targets the revision path", async () => {
    await applySkillSourceRevision(7, 3);
    expect(sentUrl()).toBe("/api/admin/skills/sources/7/revisions/3/apply");
    expect(sentInit().method).toBe("POST");
  });

  test("rollback sends the revision id as a query param", async () => {
    await rollbackSkillSource(7, 3);
    expect(sentUrl()).toBe("/api/admin/skills/sources/7/rollback?revision_id=3");
    expect(sentInit().method).toBe("POST");
  });

  test("credential rotation sends the token in the body, never the URL", async () => {
    await rotateSkillSourceCredential(7, "super-secret-token");
    expect(sentUrl()).toBe("/api/admin/skills/sources/7/rotate-credential");
    expect(sentUrl()).not.toContain("super-secret-token");
    expect(sentInit().body).toBe(JSON.stringify({ credential: "super-secret-token" }));
  });

  test("delete uses the DELETE method", async () => {
    fetchMock.mockResolvedValue({
      status: 204,
      ok: true,
      text: () => Promise.resolve(""),
      headers: new Headers(),
    } as unknown as Response);
    await deleteSkillSource(7);
    expect(sentUrl()).toBe("/api/admin/skills/sources/7");
    expect(sentInit().method).toBe("DELETE");
  });
});
