import { readdirSync, readFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

/**
 * Page-composition acceptance ratchet (EAB-41 / FE-04): ConfiguredPage must
 * compose the extracted filter/action hooks and diagnostics panels instead of
 * re-inlining them, and the fleet keeps a single AddMemberForm definition.
 */
const here = dirname(fileURLToPath(import.meta.url));
const srcRoot = resolve(here, "..", "..");

function readSource(relativePath: string): string {
  return readFileSync(resolve(srcRoot, relativePath), "utf8");
}

function sourceFiles(directory: string): string[] {
  return readdirSync(resolve(srcRoot, directory), { recursive: true, withFileTypes: true })
    .filter((entry) => entry.isFile() && /\.(ts|tsx)$/.test(entry.name))
    .map((entry) => join(entry.parentPath, entry.name));
}

describe("ConfiguredPage composition", () => {
  const page = readSource("pages/mcps/configured-page.tsx");

  it("composes the filter and per-row action hooks", () => {
    expect(page).toMatch(
      /import \{ useConfiguredMcpActions \} from "\.\/use-configured-mcp-actions";/,
    );
    expect(page).toMatch(/import \{ useMcpFilters \} from "\.\/use-mcp-filters";/);
    expect(page).toContain("useConfiguredMcpActions({");
    expect(page).toContain("useMcpFilters(rows)");
    expect(page).not.toMatch(/function useConfiguredMcpActions/);
    expect(page).not.toMatch(/function useMcpFilters/);
  });

  it("composes the diagnostics and logs panels from their own module", () => {
    expect(page).toMatch(
      /import \{ LogsDialog, McpDiagnosticsPanel \} from "\.\/configured-diagnostics";/,
    );
    expect(page).not.toMatch(/function McpDiagnosticsPanel/);
    expect(page).not.toMatch(/function LogsDialog/);
  });

  it("keeps exactly one AddMemberForm definition in the web source", () => {
    const definitions = sourceFiles(".")
      .filter((file) => !/\.test\.(ts|tsx)$/.test(file))
      .map((file) => readFileSync(file, "utf8"))
      .filter((source) => /export function AddMemberForm\b/.test(source));
    expect(definitions).toHaveLength(1);
  });
});
