#!/usr/bin/env node
/**
 * Verifies that every literal <Icon name="…" category="…" /> in src/
 * references a known icon in the local registry (src/lib/icons.ts).
 *
 * Registry-to-file, theme-variant, and shared icon asset checks are owned by
 * the canonical @jakeperalta7/ui-components/scripts/check-icons.mjs
 * (`pnpm check:icons:canonical`); `pnpm check:icons:coverage` covers
 * file/registry/catalog alias symmetry.
 *
 * Run with `pnpm check:icons`.
 */
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";

const root = new URL("..", import.meta.url).pathname.replace(/^\/([A-Za-z]:)/, "$1");
const srcDir = join(root, "src");

const errors = [];

function registryList(name) {
  const source = readFileSync(join(srcDir, "lib", "icons.ts"), "utf8");
  const match = source.match(new RegExp(`export const ${name} = \\[([\\s\\S]*?)\\] as const;`));
  if (!match) throw new Error(`registry ${name} not found in src/lib/icons.ts`);
  return [...match[1].matchAll(/"([^"]+)"/g)].map((m) => m[1]);
}

const categories = {
  ui: registryList("UI_ICONS"),
  mcp: registryList("MCP_ICONS"),
  brand: registryList("BRAND_ICONS"),
};

function walk(dir) {
  for (const entry of readdirSync(dir)) {
    const path = join(dir, entry);
    if (statSync(path).isDirectory()) walk(path);
    else if (path.endsWith(".tsx")) checkFile(path);
  }
}

function checkFile(path) {
  const source = readFileSync(path, "utf8");
  const relative = path.slice(root.length);
  for (const match of source.matchAll(/<Icon\b[^>]*?name="([^"]+)"[^>]*?category="([^"]+)"/g)) {
    const [, name, category] = match;
    if (!categories[category]?.includes(name)) {
      errors.push(`${relative}: <Icon name="${name}" category="${category}"> is not a known icon`);
    }
  }
}

walk(srcDir);

if (errors.length) {
  console.error("Icon check failed:");
  for (const error of errors) console.error(`  - ${error}`);
  process.exit(1);
}

console.log(
  `Icon usage check passed (${categories.ui.length} ui, ${categories.mcp.length} mcp, ${categories.brand.length} brand).`,
);
