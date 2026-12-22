#!/usr/bin/env node
/**
 * Proves that the route manifest, TanStack route tree, sidebar, and workspace
 * predicate agree. The manifest is the primary declaration; `router.tsx` keeps
 * literal typed paths for link inference. Run with `pnpm check:routes`.
 */
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const webRoot = dirname(dirname(fileURLToPath(import.meta.url)));
const manifest = JSON.parse(readFileSync(join(webRoot, "src", "lib", "routes.json"), "utf8"));
const routerSource = readFileSync(join(webRoot, "src", "router.tsx"), "utf8");
const layoutSource = readFileSync(
  join(webRoot, "src", "components", "layout", "gateway-app-layout.tsx"),
  "utf8",
);
const workspaceSource = readFileSync(join(webRoot, "src", "lib", "workspace-routes.ts"), "utf8");
const errors = [];

const routes = new Map();
for (const route of manifest.routes) {
  if (routes.has(route.name)) errors.push(`routes.json: duplicate route ${route.name}`);
  routes.set(route.name, route);
}

const declared = new Map();
const declaration = /const\s+(\w+)\s*=\s*create(Root)?Route\(\{([\s\S]*?)\}\);/g;
for (const match of routerSource.matchAll(declaration)) {
  const [, name, rootMarker, body] = match;
  if (declared.has(name)) errors.push(`router.tsx: duplicate route declaration ${name}`);
  declared.set(name, {
    root: Boolean(rootMarker),
    path: body.match(/\bpath:\s*"([^"]+)"/)?.[1],
    id: body.match(/\bid:\s*"([^"]+)"/)?.[1],
    parent: body.match(/getParentRoute:\s*\(\)\s*=>\s*(\w+)/)?.[1],
  });
}

for (const [name, source] of declared) {
  const spec = routes.get(name);
  if (!spec) {
    errors.push(`router.tsx: route ${name} is missing from routes.json`);
    continue;
  }
  const expectedPath = spec.path;
  if (source.path !== expectedPath) {
    errors.push(
      `routes.json: ${name} path ${JSON.stringify(spec.path)} != router ${JSON.stringify(source.path)}`,
    );
  }
  if (!source.root && source.id !== spec.id) {
    errors.push(
      `routes.json: ${name} id ${JSON.stringify(spec.id)} != router ${JSON.stringify(source.id)}`,
    );
  }
  if (source.parent !== spec.parent && !source.root) {
    errors.push(
      `routes.json: ${name} parent ${JSON.stringify(spec.parent)} != router ${JSON.stringify(source.parent)}`,
    );
  }
}
for (const name of routes.keys()) {
  if (!declared.has(name)) errors.push(`routes.json: route ${name} has no router.tsx declaration`);
}

const treeStart = routerSource.indexOf("const routeTree");
const treeEnd = routerSource.indexOf("export const router");
const treeBlock = treeStart === -1 || treeEnd === -1 ? "" : routerSource.slice(treeStart, treeEnd);
for (const name of routes.keys()) {
  if (name !== "rootRoute" && !new RegExp(`\\b${name}\\b`).test(treeBlock)) {
    errors.push(`router.tsx: route ${name} is not mounted in routeTree`);
  }
}

function fullPath(name, seen = new Set()) {
  const route = routes.get(name);
  if (!route) return null;
  if (name === "rootRoute") return "/";
  if (seen.has(name)) return null;
  seen.add(name);
  const parent = route.parent ? fullPath(route.parent, seen) : "/";
  if (parent === null) return null;
  if (!route.path || route.path === "/") return parent.replace(/\/$/, "") || "/";
  const segment = route.path.replace(/^\/+/, "");
  return `${parent === "/" ? "" : parent}/${segment}`;
}

function escapeRegex(value) {
  return value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

const patterns = [];
for (const name of routes.keys()) {
  const path = fullPath(name);
  if (!path) {
    errors.push(`routes.json: ${name} has an unresolvable parent path`);
    continue;
  }
  if (path.endsWith("/$")) {
    patterns.push(new RegExp(`^${escapeRegex(path.slice(0, -2))}(?:/.*)?$`));
  } else {
    const param = path.match(/^(.*)\/\$([A-Za-z_]\w*)$/);
    if (param) patterns.push(new RegExp(`^${escapeRegex(param[1])}/[^/]+$`));
    else patterns.push(path);
  }
  if (routes.get(name).workspaceScoped && !routes.get(name).path) {
    errors.push(`routes.json: ${name} is workspaceScoped but has no literal path`);
  }
}

function checkNav(items) {
  for (const item of items ?? []) {
    if (!item.path || !item.label || !item.route) {
      errors.push(
        `routes.json: nav entry ${JSON.stringify(item.label ?? item.path)} is incomplete`,
      );
    }
    if (!routes.has(item.route)) {
      errors.push(`routes.json: nav entry ${item.path} references unknown route ${item.route}`);
    }
    if (
      item.path &&
      !patterns.some((pattern) =>
        typeof pattern === "string" ? pattern === item.path : pattern.test(item.path),
      )
    ) {
      errors.push(`routes.json: nav path ${item.path} has no matching route`);
    }
    if (item.dynamic && item.dynamic !== "settings-sections") {
      errors.push(`routes.json: unknown nav dynamic source ${JSON.stringify(item.dynamic)}`);
    }
    checkNav(item.children);
  }
}
checkNav(manifest.nav);

if (!layoutSource.includes("visibleNavDefs")) {
  errors.push("gateway-app-layout.tsx: sidebar does not consume the route manifest");
}
if (!workspaceSource.includes("ROUTE_MANIFEST")) {
  errors.push("workspace-routes.ts: workspace scope does not come from the route manifest");
}
if (!/from\s+["']\.\/routes["']/.test(workspaceSource)) {
  errors.push("workspace-routes.ts: workspace scope must import the manifest from ./routes");
}
if (!workspaceSource.includes("workspaceScoped")) {
  errors.push("workspace-routes.ts: workspace scope must read the manifest's workspaceScoped flag");
}
// The flat list this resolver replaced must not come back as a second source
// of truth next to the manifest.
if (
  /WORKSPACE_SCOPED_PATHS|\[\s*(?:["']\/[^"']*["']\s*,\s*)+["']\/[^"']*["']\s*\]/.test(
    workspaceSource,
  )
) {
  errors.push("workspace-routes.ts: literal workspace path list must not be reintroduced");
}

if (errors.length) {
  console.error("Route check failed:");
  for (const error of errors) console.error(`  - ${error}`);
  process.exit(1);
}

console.log(
  `Route check passed (${routes.size} routes, ${patterns.length} paths, ${manifest.nav.length} nav groups).`,
);
