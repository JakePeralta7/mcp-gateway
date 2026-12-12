#!/usr/bin/env node
/**
 * Checks that every docs page owns its navigation metadata in frontmatter and
 * that the browser builds its nav from that same source. Run with `pnpm check:docs`.
 */
import { readdirSync, readFileSync } from "node:fs";
import { dirname, join, relative } from "node:path";
import { fileURLToPath } from "node:url";

const webRoot = dirname(dirname(fileURLToPath(import.meta.url)));
const docsRoot = join(webRoot, "..", "docs", "content");
const errors = [];
const ALLOWED_FIELDS = new Set(["title", "section", "order"]);

function walk(dir) {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const path = join(dir, entry.name);
    return entry.isDirectory() ? walk(path) : [path];
  });
}

function unquote(value) {
  if (value.length >= 2 && ['"', "'"].includes(value[0]) && value.endsWith(value[0])) {
    return value
      .slice(1, -1)
      .split("\\" + value[0])
      .join(value[0]);
  }
  return value;
}

function slugOf(file) {
  const rel = relative(docsRoot, file).replace(/\\/g, "/").replace(/\.md$/, "");
  if (rel === "index") return "";
  return rel.endsWith("/index") ? rel.slice(0, -"/index".length) : rel;
}

const files = walk(docsRoot)
  .filter((file) => file.endsWith(".md"))
  .sort();
const slugs = new Map();
const orders = new Map();
const pages = new Map();

for (const file of files) {
  const rel = relative(docsRoot, file).replace(/\\/g, "/");
  const raw = readFileSync(file, "utf8");
  const match = raw.match(/^---\r?\n([\s\S]*?)\r?\n---\r?\n?/);
  if (!match) {
    errors.push(`${rel}: missing frontmatter block`);
    continue;
  }

  const values = new Map();
  for (const line of match[1].split(/\r?\n/)) {
    if (!line.trim()) continue;
    const field = line.match(/^([A-Za-z_]+):\s*(.*)$/);
    if (!field) {
      errors.push(`${rel}: malformed frontmatter line ${JSON.stringify(line)}`);
      continue;
    }
    if (!ALLOWED_FIELDS.has(field[1])) {
      errors.push(`${rel}: unknown frontmatter field ${JSON.stringify(field[1])}`);
    }
    values.set(field[1], unquote(field[2].trim()));
  }

  const title = values.get("title");
  const section = values.get("section");
  const order = Number(values.get("order"));
  if (!title) errors.push(`${rel}: frontmatter needs a non-empty title`);
  if (section === undefined) errors.push(`${rel}: frontmatter needs a section`);
  if (!Number.isInteger(order)) errors.push(`${rel}: frontmatter order must be an integer`);

  pages.set(slugOf(file), { rel, section, order });
  const slug = slugOf(file);
  if (slugs.has(slug)) errors.push(`${rel}: duplicate slug ${JSON.stringify(slug)}`);
  slugs.set(slug, rel);
  if (orders.has(order)) {
    errors.push(`${rel}: order ${order} is already used by ${orders.get(order)}`);
  }
  orders.set(order, rel);
}

if (!pages.has("")) errors.push("docs/content/index.md: the overview page is required");
if (pages.get("")?.section !== "") {
  errors.push("docs/content/index.md: the overview page must have an empty section");
}

const navSource = readFileSync(join(webRoot, "src", "docs", "nav.ts"), "utf8");
if (!navSource.includes("DOCS_PAGES.map")) {
  errors.push("src/docs/nav.ts: DOCS_NAV must be generated from DOCS_PAGES frontmatter");
}
const contentSource = readFileSync(join(webRoot, "src", "docs", "content.ts"), "utf8");
if (!contentSource.includes("parseDocsFrontmatter")) {
  errors.push("src/docs/content.ts: raw Markdown must be parsed with parseDocsFrontmatter");
}

if (errors.length) {
  console.error("Docs check failed:");
  for (const error of errors) console.error(`  - ${error}`);
  process.exit(1);
}

console.log(`Docs check passed (${files.length} pages, ${slugs.size} slugs).`);
