import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

/**
 * Source-scan ratchet for the api <-> contexts module cycle: react contexts may
 * import the small me.ts query module, but me.ts must never reach back into a
 * context, and the hooks barrel must re-export (not redefine) useMe.
 */
const here = dirname(fileURLToPath(import.meta.url));
const srcRoot = resolve(here, "..");

function readSource(relativePath: string): string {
  return readFileSync(resolve(srcRoot, relativePath), "utf8");
}

describe("api/contexts module graph", () => {
  it("api/me.ts does not import react contexts", () => {
    expect(readSource("api/me.ts")).not.toMatch(/from\s+"\.\.\/contexts\//);
  });

  it("workspace-context imports useMe from ../api/me, not the hooks barrel", () => {
    const context = readSource("contexts/workspace-context.tsx");
    expect(context).toMatch(/import\s*\{[^}]*useMe[^}]*\}\s*from\s*"\.\.\/api\/me"/);
    expect(context).not.toMatch(/from\s+"\.\.\/api\/hooks"/);
  });

  it("hooks.ts does not import the workspace context", () => {
    expect(readSource("api/hooks.ts")).not.toMatch(/from\s+"\.\.\/contexts\//);
  });

  it("hooks.ts re-exports useMe from ./me without redefining it", () => {
    const hooks = readSource("api/hooks.ts");
    expect(hooks).toContain('export { useMe } from "./me"');
    expect(hooks).not.toContain("export function useMe(");
  });
});
