#!/usr/bin/env node
/**
 * Guards the descriptor-driven CRUD seam.
 *
 * Pages that still own their own dialog/delete/toast state must be named in
 * `src/resources.json` with a reason. New pages should use
 * `components/ui/resource-manager.tsx` instead of copying the legacy pattern.
 */
import { readdirSync, readFileSync, statSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const webRoot = dirname(dirname(fileURLToPath(import.meta.url)));
const manifestPath = join(webRoot, "src", "resources.json");
const pagesDir = join(webRoot, "src", "pages");
const manifest = JSON.parse(readFileSync(manifestPath, "utf8"));
const allowlist = manifest.allowlist ?? {};
const errors = [];

function walk(dir) {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) return walk(path);
    return name.endsWith(".tsx") ? [path] : [];
  });
}

const legacyPages = new Map();
for (const path of walk(pagesDir)) {
  const source = readFileSync(path, "utf8");
  const relative = path.slice(webRoot.length + 1).replace(/\\/g, "/");
  // Any file calling entity mutation hooks hand-rolls its CRUD state, whether
  // or not it imports the legacy `ui/resource` helpers. (Gating on that import
  // let skills/skill-manager.tsx evade review entirely.) Files using
  // ResourceManagerPage are exempted below; dialog subcomponents of an
  // opt-out page need their own entry naming the parent workflow.
  const usesMutation = /\buse(Create|Update|Delete|Rotate|Add|Remove)\w*\s*\(/.test(source);
  if (usesMutation) legacyPages.set(relative, source);
}

for (const [relative, source] of legacyPages) {
  if (source.includes("ResourceManagerPage")) continue;
  const entry = allowlist[relative];
  if (typeof entry !== "string" || entry.trim().length < 10) {
    errors.push(
      `${relative} hand-rolls CRUD state (mutation hooks) without ResourceManagerPage or an allowlist reason`,
    );
  }
}
for (const [relative, reason] of Object.entries(allowlist)) {
  if (!legacyPages.has(relative)) {
    errors.push(`resources.json: stale allowlist entry ${relative}`);
    continue;
  }
  if (typeof reason !== "string" || reason.trim().length < 10) {
    errors.push(`resources.json: allowlist reason for ${relative} must explain the opt-out`);
  }
}

if (errors.length) {
  console.error("Resource manager check failed:");
  for (const error of errors) console.error(`  - ${error}`);
  process.exit(1);
}
console.log(
  `Resource manager check passed (${legacyPages.size} legacy opt-outs, ` +
    `${Object.keys(allowlist).length} reviewed).`,
);
