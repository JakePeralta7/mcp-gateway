import { installVitePreloadErrorHandler } from "@jakeperalta7/ui-components/lib/preloadError";
import { afterAll, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

// The gateway's guard key; the shared helper is parameterized per app.
const STORAGE_KEY = "mcp-gateway:vite-preload-error-reload-at";

describe("vite:preloadError handler", () => {
  const reload = vi.fn(() => undefined);
  const originalLocation = window.location;
  let uninstall: (() => void) | undefined;

  beforeAll(() => {
    // jsdom's Location.reload cannot be redefined or spied on, so shadow
    // the whole location object with one that delegates reads to the real
    // Location and overrides only reload.
    const fakeLocation = Object.create(window.location) as Location;
    Object.defineProperty(fakeLocation, "reload", { configurable: true, value: reload });
    Object.defineProperty(window, "location", {
      configurable: true,
      value: fakeLocation,
      writable: true,
    });
    uninstall = installVitePreloadErrorHandler({ storageKey: STORAGE_KEY });
    // Installing again must be a no-op (registered once per storage key).
    installVitePreloadErrorHandler({ storageKey: STORAGE_KEY });
  });

  beforeEach(() => {
    reload.mockClear();
    window.sessionStorage.clear();
  });

  afterAll(() => {
    uninstall?.();
    Object.defineProperty(window, "location", {
      configurable: true,
      value: originalLocation,
      writable: true,
    });
  });

  function dispatchPreloadError(): void {
    window.dispatchEvent(new Event("vite:preloadError"));
  }

  it("reloads the page once on a preload error", () => {
    dispatchPreloadError();

    expect(reload).toHaveBeenCalledTimes(1);
  });

  it("does not reload again inside the guard window", () => {
    dispatchPreloadError();
    dispatchPreloadError();
    dispatchPreloadError();

    expect(reload).toHaveBeenCalledTimes(1);
  });

  it("reloads again once the guard window has expired", () => {
    let now = 1_000_000;
    const nowSpy = vi.spyOn(Date, "now").mockImplementation(() => now);
    try {
      dispatchPreloadError();
      now += 10_001;
      dispatchPreloadError();

      expect(reload).toHaveBeenCalledTimes(2);
    } finally {
      nowSpy.mockRestore();
    }
  });

  it("ignores non-preload errors", () => {
    window.dispatchEvent(new Event("error"));
    window.dispatchEvent(new Event("unhandledrejection"));

    expect(reload).not.toHaveBeenCalled();
  });
});
