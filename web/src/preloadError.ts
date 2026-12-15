/**
 * Stale-chunk recovery for `vite:preloadError`.
 *
 * Vite dispatches `vite:preloadError` when a dynamically imported chunk
 * (for example a lazy route chunk behind lazyRouteComponent in
 * router.tsx) fails to preload, classically because a deploy replaced
 * the hashed assets the already loaded page references. Reloading
 * fetches the current index.html and its chunk hashes, which resolves
 * the stale reference.
 *
 * Anti-loop guard: the reload timestamp is kept in sessionStorage under
 * RELOAD_GUARD_KEY. A preload error within RELOAD_GUARD_WINDOW_MS of the
 * reload-triggering error does not reload again, so a persistently
 * failing chunk (asset 404ing for every client) cannot reload-loop the
 * tab; the failure then surfaces through the normal error paths instead
 * (suppressed events skip preventDefault, so the error still propagates
 * to the router/boundary handling). After the window expires a new
 * stale episode may reload once more.
 */
const RELOAD_GUARD_KEY = "mcp-gateway:vite-preload-error-reload-at";
const RELOAD_GUARD_WINDOW_MS = 10_000;

let installed = false;

function readLastReloadAt(): number {
  try {
    return Number(window.sessionStorage.getItem(RELOAD_GUARD_KEY)) || 0;
  } catch {
    return 0;
  }
}

function rememberReloadAt(now: number): void {
  try {
    window.sessionStorage.setItem(RELOAD_GUARD_KEY, String(now));
  } catch {
    // Storage unavailable: the guard is best-effort, reload still applies.
  }
}

export function handleVitePreloadError(event?: Event): void {
  const now = Date.now();
  const lastReloadAt = readLastReloadAt();
  if (lastReloadAt > 0 && now - lastReloadAt < RELOAD_GUARD_WINDOW_MS) {
    return;
  }
  rememberReloadAt(now);
  event?.preventDefault();
  window.location.reload();
}

/** Register the handler once, at app entry (see main.tsx). */
export function installVitePreloadErrorHandler(): void {
  if (installed) {
    return;
  }
  installed = true;
  window.addEventListener("vite:preloadError", handleVitePreloadError);
}
