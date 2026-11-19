#!/usr/bin/env node
/**
 * Verifies the icon registry in src/lib/icons.ts against the SVGs shipped in
 * public/icons/, and that every literal <Icon name="…" /> in src/ exists.
 *
 * Run with `pnpm check:icons`.
 */
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";

const root = new URL("..", import.meta.url).pathname.replace(/^\/([A-Za-z]:)/, "$1");
const publicDir = join(root, "public", "icons");
const srcDir = join(root, "src");

const errors = [];

function registryList(name) {
  const source = readFileSync(join(srcDir, "lib", "icons.ts"), "utf8");
  const match = source.match(new RegExp(`export const ${name} = \\[([\\s\\S]*?)\\] as const;`));
  if (!match) throw new Error(`registry ${name} not found in src/lib/icons.ts`);
  return [...match[1].matchAll(/"([^"]+)"/g)].map((m) => m[1]);
}

function filesIn(category) {
  return readdirSync(join(publicDir, category))
    .filter((file) => file.endsWith(".svg"))
    .map((file) => file.slice(0, -4));
}

const categories = {
  ui: registryList("UI_ICONS"),
  mcp: registryList("MCP_ICONS"),
  brand: registryList("BRAND_ICONS"),
};

for (const [category, names] of Object.entries(categories)) {
  const onDisk = new Set(filesIn(category));
  for (const name of names) {
    if (!onDisk.has(name)) errors.push(`${category}: registry lists "${name}" but ${category}/${name}.svg is missing`);
  }
}

// Every theme variant referenced by MCP_THEME_FILES must exist too.
const iconsSource = readFileSync(join(srcDir, "lib", "icons.ts"), "utf8");
const themedBlock = iconsSource.match(/MCP_THEME_FILES[^{]*\{([\s\S]*?)\n\};/);
if (themedBlock) {
  const mcpFiles = new Set(filesIn("mcp"));
  for (const match of themedBlock[1].matchAll(/(light|dark):\s*"([^"]+)"/g)) {
    if (!mcpFiles.has(match[2])) {
      errors.push(`mcp: theme variant "${match[2]}" does not exist`);
    }
  }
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
