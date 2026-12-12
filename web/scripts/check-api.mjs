#!/usr/bin/env node
/**
 * Proves the admin API client stays derived from the backend API surface.
 *
 * `src/api/openapi.json` and `src/api/generated/operations.json` are produced
 * by `uv run python scripts/export_openapi.py` (also checked by the backend
 * architecture gate). This script verifies those artifacts agree, that every
 * endpoint wrapper resolves to a real operation, and that all cache keys come
 * from the single `QUERY_KEYS` factory.
 */
import { readdirSync, readFileSync, statSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const webRoot = dirname(dirname(fileURLToPath(import.meta.url)));
const apiDir = join(webRoot, "src", "api");
const sourceDir = join(webRoot, "src");
const readJson = (path) => JSON.parse(readFileSync(path, "utf8"));
const openapi = readJson(join(apiDir, "openapi.json"));
const generated = readJson(join(apiDir, "generated", "operations.json"));
const surface = readJson(join(apiDir, "api-surface.json"));
const queryKeySource = readFileSync(join(apiDir, "query-keys.ts"), "utf8");
const errors = [];

function generatedOperations(schema) {
  const methods = ["get", "post", "put", "patch", "delete", "head", "options"];
  const result = [];
  for (const path of Object.keys(schema.paths ?? {}).sort()) {
    const item = schema.paths[path];
    for (const method of methods) {
      const operation = item?.[method];
      if (!operation) continue;
      const tags = operation.tags ?? [];
      result.push({
        id: operation.operationId ?? "",
        method: method.toUpperCase(),
        path,
        tag: tags[0] ?? "",
      });
    }
  }
  return result;
}

const expectedOperations = generatedOperations(openapi);
if (JSON.stringify(generated.operations ?? []) !== JSON.stringify(expectedOperations)) {
  errors.push(
    "generated/operations.json does not match openapi.json; rerun scripts/export_openapi.py",
  );
}
const operations = Array.isArray(generated.operations) ? generated.operations : [];
const operationIds = new Set();
for (const operation of operations) {
  if (!operation.id)
    errors.push(`generated operation has no id: ${operation.method} ${operation.path}`);
  if (operationIds.has(operation.id)) errors.push(`duplicate operation id ${operation.id}`);
  operationIds.add(operation.id);
}

// --- Query keys: one factory owns every literal. ---
const keyBlock = queryKeySource.match(/export const QUERY_KEYS = \{([\s\S]*?)\n\} as const;/);
const declaredKeys = new Set(
  keyBlock ? [...keyBlock[1].matchAll(/^ {2}(\w+):/gm)].map((match) => match[1]) : [],
);
if (!keyBlock) errors.push("query-keys.ts: QUERY_KEYS declaration not found");

function walk(dir) {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) return walk(path);
    return /\.(ts|tsx)$/.test(name) ? [path] : [];
  });
}

for (const path of walk(sourceDir)) {
  const text = readFileSync(path, "utf8");
  const label = path.slice(webRoot.length + 1).replace(/\\/g, "/");
  let position = 0;
  while (true) {
    const match = /queryKey\s*:/g.exec(text.slice(position));
    if (!match) break;
    const start = position + match.index;
    const window = text.slice(start, start + 260);
    const value = window.split(/,\s*[A-Za-z_$][\w$]*\s*:/)[0];
    if (!/QUERY_KEYS\.\w+/.test(value) || /\[/.test(value)) {
      const line = text.slice(0, start).split("\n").length;
      errors.push(`${label}:${line} declares an ad-hoc queryKey outside QUERY_KEYS`);
    }
    position = start + match[0].length;
  }
  if (/\.\.\.QUERY_KEYS/.test(text) && path !== join(apiDir, "query-keys.ts")) {
    errors.push(`${label} spreads a QUERY_KEYS factory; add a named factory instead`);
  }
  for (const match of text.matchAll(/QUERY_KEYS\.(\w+)/g)) {
    if (!declaredKeys.has(match[1])) {
      errors.push(`${label} references unknown QUERY_KEYS.${match[1]}`);
    }
  }
}

// --- Endpoint wrappers: every one resolves to an OpenAPI operation. ---
function extractCallArguments(source, openParen) {
  let depth = 0;
  let state = "code";
  let templateDepth = 0;
  for (let index = openParen; index < source.length; index += 1) {
    const char = source[index];
    const next = source[index + 1];
    if (state === "code") {
      if (char === "(") depth += 1;
      else if (char === ")") {
        depth -= 1;
        if (depth === 0) return source.slice(openParen + 1, index);
      } else if (char === "'") state = "single";
      else if (char === '"') state = "double";
      else if (char === "`") state = "template";
    } else if (state === "single" || state === "double") {
      if (char === "\\") index += 1;
      else if ((state === "single" && char === "'") || (state === "double" && char === '"')) {
        state = "code";
      }
    } else if (state === "template") {
      if (char === "\\") index += 1;
      else if (char === "`") state = "code";
      else if (char === "$" && next === "{") {
        state = "templateExpr";
        templateDepth = 1;
        index += 1;
      }
    } else if (state === "templateExpr") {
      if (char === "'" || char === '"' || char === "`") state = `templateExpr-${char}`;
      else if (char === "{") templateDepth += 1;
      else if (char === "}") {
        templateDepth -= 1;
        if (templateDepth === 0) state = "template";
      }
    } else if (state.startsWith("templateExpr-")) {
      const quote = state.slice(-1);
      if (char === "\\") index += 1;
      else if (char === quote) state = "templateExpr";
    }
  }
  return "";
}

function splitTopLevel(args, separator) {
  const parts = [];
  let current = "";
  let state = "code";
  let templateDepth = 0;
  for (let index = 0; index < args.length; index += 1) {
    const char = args[index];
    const next = args[index + 1];
    if (state === "code") {
      if (char === separator) {
        parts.push(current);
        current = "";
      } else if (char === "'") {
        state = "single";
        current += char;
      } else if (char === '"') {
        state = "double";
        current += char;
      } else if (char === "`") {
        state = "template";
        current += char;
      } else if (char === "$" && next === "{") {
        state = "templateExpr";
        templateDepth = 1;
        current += "${";
        index += 1;
      } else {
        current += char;
      }
    } else if (state === "single" || state === "double") {
      current += char;
      if (char === "\\") {
        index += 1;
        current += args[index] ?? "";
      } else if ((state === "single" && char === "'") || (state === "double" && char === '"')) {
        state = "code";
      }
    } else if (state === "template") {
      current += char;
      if (char === "\\") {
        index += 1;
        current += args[index] ?? "";
      } else if (char === "`") state = "code";
      else if (char === "$" && next === "{") {
        state = "templateExpr";
        templateDepth = 1;
        current += "{";
        index += 1;
      }
    } else if (state === "templateExpr") {
      current += char;
      if (char === "'" || char === '"' || char === "`") state = `templateExpr-${char}`;
      else if (char === "{") templateDepth += 1;
      else if (char === "}") {
        templateDepth -= 1;
        if (templateDepth === 0) state = "template";
      }
    } else {
      current += char;
      const quote = state.slice(-1);
      if (char === "\\") {
        index += 1;
        current += args[index] ?? "";
      } else if (char === quote) state = "templateExpr";
    }
  }
  parts.push(current);
  return parts;
}

function normalizePath(expression) {
  let path = expression.trim();
  if (
    (path.startsWith("`") && path.endsWith("`")) ||
    (path.startsWith('"') && path.endsWith('"')) ||
    (path.startsWith("'") && path.endsWith("'"))
  ) {
    path = path.slice(1, -1);
  }
  path = path.replace(/\?[\s\S]*$/, "");
  // Revision/query helpers are declared elsewhere; they never add a path segment.
  path = path.replace(/\$\{(?:query|revisionQuery\([^}]*\))\}/g, "");
  path = path.replace(/\$\{encodeURIComponent\(\s*(\w+)\s*\)\}/g, "{param}");
  path = path.replace(/\$\{[^}]*\}/g, "{param}");
  return path.replace(/`/g, "");
}

function shape(path) {
  return path
    .split("/")
    .map((segment) => (/^\{.*\}$/.test(segment) ? "{}" : segment))
    .join("/");
}

const keyOf = (operation) => `${operation.method} ${shape(operation.path)}`;
const operationsByShape = new Map();
for (const operation of operations) {
  const key = keyOf(operation);
  if (!operationsByShape.has(key)) operationsByShape.set(key, []);
  operationsByShape.get(key).push(operation);
}

const wrappers = [];
for (const file of ["endpoints.ts", "skills.ts"]) {
  const source = readFileSync(join(apiDir, file), "utf8");
  const pattern = /export async function\s+(\w+)\s*\(/g;
  for (const match of source.matchAll(pattern)) {
    const next = source.indexOf("\nexport async function", match.index + 1);
    const end = next === -1 ? source.length : next;
    const call = source.indexOf("apiFetch(", match.index);
    if (call === -1 || call > end) continue;
    const args = extractCallArguments(source, call + "apiFetch".length);
    if (!args) {
      errors.push(`${file}: could not parse apiFetch call in ${match[1]}`);
      continue;
    }
    const [pathExpression] = splitTopLevel(args, ",");
    const method = /\bmethod\s*:\s*"([A-Z]+)"/.exec(args)?.[1] ?? "GET";
    wrappers.push({ file, name: match[1], method, path: normalizePath(pathExpression) });
  }
}

const wrapperNames = new Set();
const coveredOperationIds = new Set();
for (const wrapper of wrappers) {
  if (wrapperNames.has(wrapper.name)) errors.push(`duplicate endpoint wrapper ${wrapper.name}`);
  wrapperNames.add(wrapper.name);
  const candidates = operationsByShape.get(`${wrapper.method} ${shape(wrapper.path)}`) ?? [];
  if (candidates.length !== 1) {
    errors.push(
      `${wrapper.file}: ${wrapper.name} (${wrapper.method} ${wrapper.path}) ` +
        `matches ${candidates.length} backend operations`,
    );
    continue;
  }
  coveredOperationIds.add(candidates[0].id);
}

const backendOnly = surface.backendOnly ?? {};
for (const operation of operations) {
  if (coveredOperationIds.has(operation.id) || operation.id in backendOnly) continue;
  errors.push(
    `${operation.id} (${operation.method} ${operation.path}) has no endpoint wrapper or backendOnly reason`,
  );
}
for (const [id, reason] of Object.entries(backendOnly)) {
  if (!operationIds.has(id)) errors.push(`api-surface.json: stale backendOnly operation ${id}`);
  if (typeof reason !== "string" || reason.trim().length < 10) {
    errors.push(`api-surface.json: backendOnly reason for ${id} must explain the consumer`);
  }
}

if (errors.length) {
  console.error("API surface check failed:");
  for (const error of errors) console.error(`  - ${error}`);
  process.exit(1);
}
console.log(
  `API surface check passed (${operations.length} operations, ${wrappers.length} wrappers, ` +
    `${Object.keys(backendOnly).length} backend-only).`,
);
