#!/usr/bin/env node
/**
 * Symmetry gate for the icon registries and MCP catalog aliases.
 *
 * `check:icons:canonical` proves every registered icon has a file, while
 * `check:icons` validates literal `<Icon>` usage against the registry. This
 * script proves the reverse (every file is registered, allowed as a shared-only
 * icon, or an explicit theme variant) and that every shipped catalog key has an
 * alias.
 */
import { readdirSync, readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const webRoot = dirname(dirname(fileURLToPath(import.meta.url)));
const repoRoot = join(webRoot, "..");
const iconsDir = join(webRoot, "icons");
const iconsSource = readFileSync(join(webRoot, "src", "lib", "icons.ts"), "utf8");
const aliasSource = readFileSync(join(webRoot, "src", "lib", "mcp-icons.json"), "utf8");
const aliases = JSON.parse(aliasSource);
const errors = [];

// Finite allowlist: these SVGs belong to the shared Ampy3 UI but are not used
// by this app's Icon registry. Adding here is a reviewed policy change.
const SHARED_ONLY_ICONS = new Set([
  "ampy3",
  "deezer",
  "jellyfin",
  "opencode",
  "plex",
  "spotify",
  "ytmusic",
  "zigbee2mqtt",
]);

function registryList(name) {
  const match = iconsSource.match(
    new RegExp(`export const ${name} = \\[([\\s\\S]*?)\\] as const;`),
  );
  if (!match) throw new Error(`registry ${name} not found in src/lib/icons.ts`);
  return [...match[1].matchAll(/"([^"]+)"/g)].map((item) => item[1]);
}

const registered = new Set([
  ...registryList("UI_ICONS"),
  ...registryList("MCP_ICONS"),
  ...registryList("BRAND_ICONS"),
]);

const themeVariants = new Set();
const themedBlock = iconsSource.match(/MCP_THEME_FILES[^{]*\{([\s\S]*?)\n\};/);
for (const match of (themedBlock?.[1] ?? "").matchAll(/:\s*\{([\s\S]*?)\}/g)) {
  for (const file of match[1].matchAll(/(?:light|dark):\s*"([^"]+)"/g)) {
    themeVariants.add(file[1]);
  }
}

const onDisk = readdirSync(iconsDir)
  .filter((file) => file.endsWith(".svg"))
  .map((file) => file.slice(0, -4));
for (const name of onDisk) {
  if (!registered.has(name) && !themeVariants.has(name) && !SHARED_ONLY_ICONS.has(name)) {
    errors.push(`icons: "${name}.svg" is not registered, themed, or allowlisted as shared-only`);
  }
}

const catalogDir = join(repoRoot, "app", "mcps", "catalog_data");
const catalogKeys = readdirSync(catalogDir)
  .filter((file) => file.endsWith(".yaml"))
  .flatMap((file) => {
    const text = readFileSync(join(catalogDir, file), "utf8");
    const key = text.match(/^key:\s*([^\s#]+)/m)?.[1];
    return key ? [key] : [];
  })
  .sort();

const aliasKeys = Object.keys(aliases);
if (JSON.stringify(aliasKeys) !== JSON.stringify([...aliasKeys].sort())) {
  errors.push("mcp-icons.json: alias keys must be sorted");
}
const catalogSet = new Set(catalogKeys);
const aliasSet = new Set(aliasKeys);
for (const key of catalogKeys.filter((key) => !aliasSet.has(key))) {
  errors.push(`mcp-icons.json: catalog key "${key}" has no icon alias`);
}
for (const key of aliasKeys.filter((key) => !catalogSet.has(key))) {
  errors.push(`mcp-icons.json: alias "${key}" has no shipped catalog entry`);
}
for (const [key, name] of Object.entries(aliases)) {
  if (!registryList("MCP_ICONS").includes(name)) {
    errors.push(`mcp-icons.json: alias "${key}" targets unregistered MCP icon "${name}"`);
  }
}

if (errors.length) {
  console.error("Icon coverage check failed:");
  for (const error of errors) console.error(`  - ${error}`);
  process.exit(1);
}

console.log(
  `Icon coverage passed (${onDisk.length} files, ${registered.size} registered, ${catalogKeys.length} catalog aliases).`,
);
