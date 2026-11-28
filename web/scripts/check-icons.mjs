#!/usr/bin/env node
/**
 * Verifies the icon registry in src/lib/icons.ts against the flat SVGs served
 * from the shared `web/icons` submodule, and that every literal
 * <Icon name="…" /> in src/ exists.
 *
 * Run with `pnpm check:icons`.
 */
import { readFileSync, readdirSync, statSync } from "node:fs";
import { join } from "node:path";

const root = new URL("..", import.meta.url).pathname.replace(/^\/([A-Za-z]:)/, "$1");
const iconsDir = join(root, "icons");
const srcDir = join(root, "src");

const errors = [];

function registryList(name) {
  const source = readFileSync(join(srcDir, "lib", "icons.ts"), "utf8");
  const match = source.match(new RegExp(`export const ${name} = \\[([\\s\\S]*?)\\] as const;`));
  if (!match) throw new Error(`registry ${name} not found in src/lib/icons.ts`);
  return [...match[1].matchAll(/"([^"]+)"/g)].map((m) => m[1]);
}

function filesIn() {
  return readdirSync(iconsDir)
    .filter((file) => file.endsWith(".svg"))
    .map((file) => file.slice(0, -4));
}

const categories = {
  ui: registryList("UI_ICONS"),
  mcp: registryList("MCP_ICONS"),
  brand: registryList("BRAND_ICONS"),
};

const onDisk = new Set(filesIn());
for (const [category, names] of Object.entries(categories)) {
  for (const name of names) {
    if (!onDisk.has(name)) errors.push(`${category}: "${name}.svg" is missing from web/icons`);
  }
}

// Every theme variant referenced by MCP_THEME_FILES must exist too.
const iconsSource = readFileSync(join(srcDir, "lib", "icons.ts"), "utf8");
const themedBlock = iconsSource.match(/MCP_THEME_FILES[^{]*\{([\s\S]*?)\n\};/);
if (themedBlock) {
  for (const match of themedBlock[1].matchAll(/(light|dark):\s*"([^"]+)"/g)) {
    if (!onDisk.has(match[2])) errors.push(`mcp: theme variant "${match[2]}.svg" does not exist`);
  }
}

// Validate standalone exported icon URLs (e.g. the shared footer icon).
for (const match of iconsSource.matchAll(/export const \w+ = "(\/[^"]+\.svg)";/g)) {
  const name = match[1].slice(1, -4);
  if (!onDisk.has(name)) errors.push(`shared: "${match[1]}" does not exist in web/icons`);
}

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
  `Icon check passed (${categories.ui.length} ui, ${categories.mcp.length} mcp, ${categories.brand.length} brand).`,
);
