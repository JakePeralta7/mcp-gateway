import { readdirSync, readFileSync } from "node:fs";
import { dirname, join, relative, sep } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

/**
 * Source-scan architecture guard for the SPA module graph.
 *
 * Layering contract:
 * - lib never imports api/, pages/, components/, contexts/, or React/UI modules.
 * - api/, components/, and contexts/ never import pages/.
 * - pages/ may import shared layers and its own page directory, never another page.
 * - runtime imports (static, re-export, side-effect, dynamic) must be acyclic.
 *   Type-only edges are analyzed separately so type-only cycles stay visible
 *   without being counted as runtime cycles.
 * - *.test.* / *.spec.* files and src/test/ harness modules are excluded.
 *
 * Import syntax recognized by the scanner: static imports/re-exports (comments
 * inside clauses are stripped), side-effect imports, literal dynamic imports
 * (single/double/backtick literals, comments, and an options second argument),
 * and type-position `import()` in type aliases, type annotations, `as`/
 * `satisfies`, interface `extends`, return annotations, and type blocks.
 * Non-literal dynamic imports (`import(name)`, template interpolation) are
 * reported as violations because they cannot be analyzed statically.
 *
 * The allowlist is release-gated: every entry names an owner, a reason, and a
 * removeBy date, and stale/expired/invalid entries fail the guard.
 */

type RuleId =
  | "lib-boundary"
  | "lib-ui-import"
  | "layer-to-pages"
  | "pages-cross-page"
  | "runtime-cycle"
  | "dynamic-import-non-literal";

interface AllowlistEntry {
  from: string;
  to: string;
  rule: RuleId;
  owner: string;
  reason: string;
  removeBy: string;
}

interface ParsedImport {
  from: string;
  specifier: string;
  typeOnly: boolean;
  target: string | null;
  nonLiteral: boolean;
}

interface Violation {
  rule: RuleId;
  from: string;
  to: string;
  detail: string;
}

interface GuardResult {
  violations: Violation[];
  runtimeCycles: string[][];
  typeOnlyCycles: string[][];
  staleAllowlist: AllowlistEntry[];
  allowlistErrors: string[];
}

const here = dirname(fileURLToPath(import.meta.url));
const srcRoot = here;

const ALLOWLIST: readonly AllowlistEntry[] = [
  {
    from: "pages/policies/policy-form.tsx",
    to: "pages/mcps/mcp-tools-dialog.tsx",
    rule: "pages-cross-page",
    owner: "mcp-gateway-frontend",
    reason:
      "Policies form opens the MCP tools picker dialog owned by the MCPs page; promote the dialog to components/ when the MCP tools picker gains another consumer.",
    removeBy: "2027-06-30",
  },
];

const FORBIDDEN_LIB_LAYERS = new Set(["api", "pages", "components", "contexts"]);
const PAGE_CONSUMERS = new Set(["api", "components", "contexts"]);
// src/lib is pure: relative modules only. Add a specifier here only with an
// explicit purity justification; the default is to deny all externals.
const LIB_ALLOWED_EXTERNAL_IMPORTS = new Set<string>([]);

function layerOf(path: string): string {
  return path.split("/")[0] ?? "";
}

function isTestFile(path: string): boolean {
  return /\.(test|spec)\.(ts|tsx)$/.test(path) || path.startsWith("test/");
}

function pageDomain(path: string): string | null {
  const parts = path.split("/");
  return parts[0] === "pages" ? (parts[1] ?? "") : null;
}

function isForbiddenLibExternalImport(specifier: string): boolean {
  return !specifier.startsWith(".") && !LIB_ALLOWED_EXTERNAL_IMPORTS.has(specifier);
}

function stripComments(source: string): string {
  let out = "";
  let index = 0;
  let state: "code" | "line" | "block" | "single" | "double" | "template" = "code";
  while (index < source.length) {
    const char = source[index];
    const next = source[index + 1];
    if (state === "code") {
      if (char === "/" && next === "/") {
        state = "line";
        index += 2;
        continue;
      }
      if (char === "/" && next === "*") {
        state = "block";
        index += 2;
        continue;
      }
      if (char === "'") state = "single";
      else if (char === '"') state = "double";
      else if (char === "`") state = "template";
      out += char;
      index += 1;
      continue;
    }
    if (state === "line") {
      if (char === "\n") {
        state = "code";
        out += char;
      }
      index += 1;
      continue;
    }
    if (state === "block") {
      if (char === "*" && next === "/") {
        state = "code";
        index += 2;
        continue;
      }
      if (char === "\n") out += char;
      index += 1;
      continue;
    }
    out += char;
    if ((state === "single" || state === "double" || state === "template") && char === "\\") {
      out += next ?? "";
      index += 2;
      continue;
    }
    if (
      (state === "single" && char === "'") ||
      (state === "double" && char === '"') ||
      (state === "template" && char === "`")
    ) {
      state = "code";
    }
    index += 1;
  }
  return out;
}

function clauseIsTypeOnly(clause: string, typeKeyword: boolean): boolean {
  if (typeKeyword) return true;
  const trimmed = clause.trim();
  if (!trimmed.startsWith("{")) return false;
  const inner = trimmed.slice(1, trimmed.lastIndexOf("}"));
  const specifiers = inner
    .split(",")
    .map((item) => item.trim())
    .filter(Boolean);
  return specifiers.length > 0 && specifiers.every((item) => /^type\s+/.test(item));
}

function isInsideTypeBlock(text: string, index: number): boolean {
  let depth = 0;
  for (let cursor = index - 1; cursor >= 0; cursor -= 1) {
    const char = text[cursor];
    if (char === "}") {
      depth += 1;
    } else if (char === "{") {
      if (depth === 0) {
        const before = text.slice(0, cursor);
        const boundary = Math.max(before.lastIndexOf(";"), before.lastIndexOf("}"));
        const declaration = before.slice(boundary + 1).trim();
        return /^(?:export\s+)?(?:declare\s+)?(?:type|interface)\b/.test(declaration);
      }
      depth -= 1;
    }
  }
  return false;
}

function isTypePositionDynamicImport(text: string, index: number): boolean {
  const prefix = text.slice(0, index);
  const start = Math.max(prefix.lastIndexOf(";"), prefix.lastIndexOf("{"), prefix.lastIndexOf("}"));
  const tail = prefix.slice(start + 1).trim();
  if (/\b(?:export\s+)?type\s+[A-Za-z_$][\w$]*(?:\s*<[^;]*>)?\s*=\s*$/.test(tail)) return true;
  if (/\b(?:const|let|var|function|interface|type)\b[^=;{}]*:\s*$/.test(tail)) return true;
  if (/\b(?:as|satisfies)\s*$/.test(tail)) return true;
  if (/\binterface\b[^;{}]*\bextends\s*$/.test(tail)) return true;
  if (/\)\s*:\s*$/.test(tail)) return true;
  return isInsideTypeBlock(text, index);
}

interface ExtractedImport {
  specifier: string;
  typeOnly: boolean;
  nonLiteral?: boolean;
}

function extractDynamicImportArgument(
  text: string,
  openParenIndex: number,
): { specifier: string; nonLiteral: boolean } {
  let cursor = openParenIndex;
  while (cursor < text.length && /\s/.test(text[cursor] ?? "")) cursor += 1;
  const quote = text[cursor];
  if (quote !== '"' && quote !== "'" && quote !== "`") {
    return { specifier: "<dynamic>", nonLiteral: true };
  }
  let specifier = "";
  let escaped = false;
  for (cursor += 1; cursor < text.length; cursor += 1) {
    const char = text[cursor];
    if (escaped) {
      specifier += char;
      escaped = false;
      continue;
    }
    if (char === "\\") {
      specifier += char;
      escaped = true;
      continue;
    }
    if (quote === "`" && char === "$" && text[cursor + 1] === "{") {
      return { specifier: "<dynamic>", nonLiteral: true };
    }
    if (char === quote) break;
    specifier += char;
  }
  return { specifier, nonLiteral: false };
}

function extractImports(source: string): ExtractedImport[] {
  const text = stripComments(source);
  const found: ExtractedImport[] = [];
  const declaration = /\b(import|export)\s+(type\s+)?([^;"'`]*?)\s+from\s+["']([^"']+)["']/g;
  for (const match of text.matchAll(declaration)) {
    const [, , typeKeyword, clause, specifier] = match;
    found.push({
      specifier,
      typeOnly: clauseIsTypeOnly(clause, Boolean(typeKeyword)),
    });
  }
  for (const match of text.matchAll(/\bimport\s+["']([^"']+)["']/g)) {
    found.push({ specifier: match[1], typeOnly: false });
  }
  const dynamicCall = /\bimport\s*\(/g;
  for (const match of text.matchAll(dynamicCall)) {
    const openParenIndex = (match.index ?? 0) + match[0].length;
    const { specifier, nonLiteral } = extractDynamicImportArgument(text, openParenIndex);
    const typeOnly = isTypePositionDynamicImport(text, match.index ?? 0);
    found.push({ specifier, typeOnly: typeOnly && !nonLiteral, nonLiteral });
  }
  return found;
}

function resolveSpecifier(
  fromPath: string,
  specifier: string,
  knownFiles: Set<string>,
): string | null {
  if (!specifier.startsWith(".")) return null;
  const base = fromPath.includes("/") ? fromPath.slice(0, fromPath.lastIndexOf("/")) : "";
  const parts = `${base}/${specifier}`.split("/");
  const stack: string[] = [];
  for (const part of parts) {
    if (!part || part === ".") continue;
    if (part === "..") stack.pop();
    else stack.push(part);
  }
  const target = stack.join("/").replace(/\?.*$/, "");
  if (/\.(css|json)$/.test(target)) return null;
  for (const candidate of [
    target,
    `${target}.ts`,
    `${target}.tsx`,
    `${target}/index.ts`,
    `${target}/index.tsx`,
  ]) {
    if (knownFiles.has(candidate)) return candidate;
  }
  return null;
}

function collectImports(files: Map<string, string>): ParsedImport[] {
  const knownFiles = new Set(files.keys());
  const imports: ParsedImport[] = [];
  for (const [from, source] of files) {
    if (isTestFile(from)) continue;
    for (const { specifier, typeOnly, nonLiteral } of extractImports(source)) {
      const requiresStaticSpecifier = nonLiteral === true;
      imports.push({
        from,
        specifier,
        typeOnly,
        target: requiresStaticSpecifier ? null : resolveSpecifier(from, specifier, knownFiles),
        nonLiteral: requiresStaticSpecifier,
      });
    }
  }
  return imports;
}

function stronglyConnectedComponents(graph: Map<string, Set<string>>): string[][] {
  const indexByNode = new Map<string, number>();
  const lowLink = new Map<string, number>();
  const stack: string[] = [];
  const onStack = new Set<string>();
  const components: string[][] = [];
  let nextIndex = 0;

  const visit = (node: string) => {
    indexByNode.set(node, nextIndex);
    lowLink.set(node, nextIndex);
    nextIndex += 1;
    stack.push(node);
    onStack.add(node);
    for (const next of graph.get(node) ?? []) {
      if (!indexByNode.has(next)) {
        visit(next);
        const currentLow = lowLink.get(node);
        const nextLow = lowLink.get(next);
        if (currentLow !== undefined && nextLow !== undefined) {
          lowLink.set(node, Math.min(currentLow, nextLow));
        }
      } else if (onStack.has(next)) {
        const currentLow = lowLink.get(node);
        const nextIndexValue = indexByNode.get(next);
        if (currentLow !== undefined && nextIndexValue !== undefined) {
          lowLink.set(node, Math.min(currentLow, nextIndexValue));
        }
      }
    }
    if (lowLink.get(node) === indexByNode.get(node)) {
      const component: string[] = [];
      let current = node;
      do {
        const popped = stack.pop();
        if (popped === undefined) break;
        current = popped;
        onStack.delete(current);
        component.push(current);
      } while (current !== node);
      const selfLoop = component.length === 1 && graph.get(node)?.has(node);
      if (component.length > 1 || selfLoop) components.push(component.sort());
    }
  };

  for (const node of graph.keys()) {
    if (!indexByNode.has(node)) visit(node);
  }
  return components.sort((a, b) => a.join("\u0000").localeCompare(b.join("\u0000")));
}

function cycleKey(cycle: string[]): string {
  return cycle.join("\u0000");
}

function validateAllowlist(entries: readonly AllowlistEntry[], today: string): string[] {
  const errors: string[] = [];
  const keys = new Set<string>();
  for (const entry of entries) {
    const label = `${entry.rule} ${entry.from} -> ${entry.to}`;
    if (!entry.from.trim() || !entry.to.trim()) {
      errors.push(`${label}: allowlist entry needs from and to`);
    }
    for (const field of ["owner", "reason", "removeBy"] as const) {
      const value = entry[field];
      if (typeof value !== "string" || value.trim() === "") {
        errors.push(`${label}: allowlist entry needs ${field}`);
      }
    }
    if (!/^\d{4}-\d{2}-\d{2}$/.test(entry.removeBy)) {
      errors.push(`${label}: removeBy must be YYYY-MM-DD`);
    } else {
      const parsed = new Date(`${entry.removeBy}T00:00:00.000Z`);
      const roundTrips =
        !Number.isNaN(parsed.getTime()) && parsed.toISOString().slice(0, 10) === entry.removeBy;
      if (!roundTrips) {
        errors.push(`${label}: removeBy is not a valid date`);
      } else if (entry.removeBy < today) {
        errors.push(`${label}: allowlist entry expired on ${entry.removeBy}`);
      }
    }
    const key = `${entry.rule}|${entry.from}|${entry.to}`;
    if (keys.has(key)) errors.push(`${label}: duplicate allowlist entry`);
    keys.add(key);
  }
  return errors;
}

function analyzeModuleGraph(
  allFiles: Map<string, string>,
  allowlist: readonly AllowlistEntry[],
  today: string,
): GuardResult {
  const files = new Map([...allFiles].filter(([path]) => !isTestFile(path)));
  const imports = collectImports(files);
  const allowlistKey = (rule: RuleId, from: string, to: string) => `${rule}|${from}|${to}`;
  const allowlistByKey = new Map(
    allowlist.map((entry) => [allowlistKey(entry.rule, entry.from, entry.to), entry]),
  );
  const usedAllowlist = new Set<AllowlistEntry>();
  const allowlistErrors = validateAllowlist(allowlist, today);
  const rawViolations = new Map<string, Violation>();

  for (const parsed of imports) {
    if (parsed.nonLiteral) {
      const key = allowlistKey("dynamic-import-non-literal", parsed.from, "<dynamic>");
      rawViolations.set(key, {
        rule: "dynamic-import-non-literal",
        from: parsed.from,
        to: "<dynamic>",
        detail: "dynamic import() must use a string literal so edges stay static",
      });
      continue;
    }
    const fromLayer = layerOf(parsed.from);
    if (fromLayer === "lib") {
      if (parsed.target && FORBIDDEN_LIB_LAYERS.has(layerOf(parsed.target))) {
        const key = allowlistKey("lib-boundary", parsed.from, parsed.target);
        rawViolations.set(key, {
          rule: "lib-boundary",
          from: parsed.from,
          to: parsed.target,
          detail: `lib must not import ${layerOf(parsed.target)}/`,
        });
      }
      if (isForbiddenLibExternalImport(parsed.specifier)) {
        const key = allowlistKey("lib-ui-import", parsed.from, parsed.specifier);
        rawViolations.set(key, {
          rule: "lib-ui-import",
          from: parsed.from,
          to: parsed.specifier,
          detail: "lib must stay free of external React/UI/transport imports",
        });
      }
    }
    if (!parsed.target) continue;
    const toLayer = layerOf(parsed.target);
    if (PAGE_CONSUMERS.has(fromLayer) && toLayer === "pages") {
      const key = allowlistKey("layer-to-pages", parsed.from, parsed.target);
      rawViolations.set(key, {
        rule: "layer-to-pages",
        from: parsed.from,
        to: parsed.target,
        detail: `${fromLayer}/ must not import pages/`,
      });
    }
    if (fromLayer === "pages" && toLayer === "pages") {
      const fromDomain = pageDomain(parsed.from);
      const toDomain = pageDomain(parsed.target);
      if (fromDomain !== toDomain) {
        const key = allowlistKey("pages-cross-page", parsed.from, parsed.target);
        rawViolations.set(key, {
          rule: "pages-cross-page",
          from: parsed.from,
          to: parsed.target,
          detail: `pages/${fromDomain} must not import pages/${toDomain}`,
        });
      }
    }
  }

  const violations: Violation[] = [];
  for (const [key, violation] of rawViolations) {
    const allowed = allowlistByKey.get(key);
    if (allowed) {
      usedAllowlist.add(allowed);
    } else {
      violations.push(violation);
    }
  }
  violations.sort(
    (left, right) =>
      left.rule.localeCompare(right.rule) ||
      left.from.localeCompare(right.from) ||
      left.to.localeCompare(right.to),
  );

  // Cycle detection: a runtime-cycle allowlist entry is used only when its
  // runtime edge participates in a baseline runtime cycle. Suppressed runtime
  // edges are excluded from both the runtime and combined graphs so an
  // allowlisted runtime cycle cannot reappear as a type-only cycle.
  const addEdge = (graph: Map<string, Set<string>>, from: string, to: string) => {
    const targets = graph.get(from);
    if (targets) targets.add(to);
    else graph.set(from, new Set([to]));
  };
  const buildGraph = (edges: { from: string; to: string }[]) => {
    const graph = new Map<string, Set<string>>();
    for (const edge of edges) addEdge(graph, edge.from, edge.to);
    return graph;
  };
  const edgeKey = (from: string, to: string) => `${from}\u0000${to}`;
  const runtimeImports = imports.filter(
    (parsed) => !parsed.nonLiteral && !parsed.typeOnly && parsed.target,
  );
  const baselineRuntimeGraph = buildGraph(
    runtimeImports.map((parsed) => ({ from: parsed.from, to: parsed.target ?? "" })),
  );
  const baselineCycles = stronglyConnectedComponents(baselineRuntimeGraph);
  const cyclicComponent = new Map<string, number>();
  baselineCycles.forEach((cycle, index) => {
    for (const node of cycle) cyclicComponent.set(node, index);
  });
  const suppressedRuntimeEdges = new Set<string>();
  for (const parsed of runtimeImports) {
    const target = parsed.target;
    if (!target) continue;
    const entry = allowlistByKey.get(allowlistKey("runtime-cycle", parsed.from, target));
    if (!entry) continue;
    const fromComponent = cyclicComponent.get(parsed.from);
    const toComponent = cyclicComponent.get(target);
    if (fromComponent !== undefined && fromComponent === toComponent) {
      usedAllowlist.add(entry);
      suppressedRuntimeEdges.add(edgeKey(parsed.from, target));
    }
  }

  const runtimeGraph = new Map<string, Set<string>>();
  const combinedGraph = new Map<string, Set<string>>();
  for (const parsed of imports) {
    if (parsed.nonLiteral || !parsed.target) continue;
    if (parsed.typeOnly) {
      addEdge(combinedGraph, parsed.from, parsed.target);
      continue;
    }
    if (suppressedRuntimeEdges.has(edgeKey(parsed.from, parsed.target))) continue;
    addEdge(runtimeGraph, parsed.from, parsed.target);
    addEdge(combinedGraph, parsed.from, parsed.target);
  }

  const runtimeCycles = stronglyConnectedComponents(runtimeGraph);
  const combinedCycles = stronglyConnectedComponents(combinedGraph);
  const runtimeKeys = new Set(runtimeCycles.map(cycleKey));
  const typeOnlyCycles = combinedCycles.filter((cycle) => !runtimeKeys.has(cycleKey(cycle)));

  const staleAllowlist = allowlist.filter((entry) => !usedAllowlist.has(entry));

  return {
    violations,
    runtimeCycles,
    typeOnlyCycles,
    staleAllowlist,
    allowlistErrors,
  };
}

function collectSourceFiles(root: string): Map<string, string> {
  const files = new Map<string, string>();
  const walk = (dir: string) => {
    for (const entry of readdirSync(dir, { withFileTypes: true })) {
      const path = join(dir, entry.name);
      if (entry.isDirectory()) {
        walk(path);
      } else if (/\.(ts|tsx)$/.test(entry.name)) {
        const relativePath = relative(root, path).split(sep).join("/");
        files.set(relativePath, readFileSync(path, "utf8"));
      }
    }
  };
  walk(root);
  return files;
}

function todayIso(): string {
  return new Date().toISOString().slice(0, 10);
}

describe("architecture boundaries", () => {
  it("has no layering, cycle, allowlist, or stale-entry violations", () => {
    const result = analyzeModuleGraph(collectSourceFiles(srcRoot), ALLOWLIST, todayIso());
    expect(result.allowlistErrors).toEqual([]);
    expect(result.violations).toEqual([]);
    expect(result.runtimeCycles).toEqual([]);
    expect(result.typeOnlyCycles).toEqual([]);
    expect(result.staleAllowlist).toEqual([]);
  });

  it("fails lib imports of api/pages/components/contexts", () => {
    const files = new Map([
      ["lib/a.ts", 'import { x } from "../api/client";\n'],
      ["api/client.ts", "export const x = 1;\n"],
    ]);
    const result = analyzeModuleGraph(files, [], todayIso());
    expect(result.violations.map((v) => v.rule)).toEqual(["lib-boundary"]);
  });

  it("fails React, UI, and shared transport imports from lib", () => {
    const files = new Map([
      ["lib/a.ts", 'import { Icon } from "lucide-react";\n'],
      ["lib/b.ts", 'import React from "react";\n'],
      ["lib/c.ts", 'import { TimeoutError } from "@jakeperalta7/ui-components/lib/http";\n'],
      ["lib/theme.ts", 'import { useTheme } from "@ui/hooks/useTheme";\n'],
    ]);
    const result = analyzeModuleGraph(files, [], todayIso());
    expect(result.violations.map((v) => `${v.from}:${v.detail}`)).toEqual([
      "lib/a.ts:lib must stay free of external React/UI/transport imports",
      "lib/b.ts:lib must stay free of external React/UI/transport imports",
      "lib/c.ts:lib must stay free of external React/UI/transport imports",
      "lib/theme.ts:lib must stay free of external React/UI/transport imports",
    ]);
  });

  it("resolves relative imports from root-level modules", () => {
    const files = new Map([
      ["router.tsx", 'import { page } from "./pages/audit/audit-page";\n'],
      ["pages/audit/audit-page.tsx", 'import { app } from "../../router";\n'],
    ]);
    const result = analyzeModuleGraph(files, [], todayIso());
    expect(result.runtimeCycles).toEqual([["pages/audit/audit-page.tsx", "router.tsx"]]);
  });

  it("flags non-literal dynamic imports and supports literal/comment/options forms", () => {
    for (const source of [
      "const a = await import(name);\n",
      // biome-ignore lint/suspicious/noTemplateCurlyInString: fixture source is a template-literal import
      "const b = await import(`./${name}`);\n",
    ]) {
      const nonLiteral = new Map([["lib/a.ts", source]]);
      const nonLiteralResult = analyzeModuleGraph(nonLiteral, [], todayIso());
      expect(nonLiteralResult.violations.map((v) => v.rule)).toEqual([
        "dynamic-import-non-literal",
      ]);
    }

    const optionsAndComment = new Map([
      [
        "lib/a.ts",
        'const a = import(/* webpackChunkName: "b" */ "./b", { with: { type: "json" } });\n',
      ],
      ["lib/b.ts", 'import { a } from "./a";\n'],
    ]);
    expect(analyzeModuleGraph(optionsAndComment, [], todayIso()).runtimeCycles).toEqual([
      ["lib/a.ts", "lib/b.ts"],
    ]);

    const templateLiteral = new Map([
      ["lib/a.ts", "const a = import(`./b`);\n"],
      ["lib/b.ts", 'import { a } from "./a";\n'],
    ]);
    expect(analyzeModuleGraph(templateLiteral, [], todayIso()).runtimeCycles).toEqual([
      ["lib/a.ts", "lib/b.ts"],
    ]);

    const commentedStatic = new Map([
      ["lib/a.ts", 'import /* comment */ { b } from /* comment */ "./b";\n'],
      ["lib/b.ts", 'import { a } from "./a";\n'],
    ]);
    expect(analyzeModuleGraph(commentedStatic, [], todayIso()).runtimeCycles).toEqual([
      ["lib/a.ts", "lib/b.ts"],
    ]);
  });

  it("treats type-position dynamic import() as type-only", () => {
    const cases = [
      'export type B = import("./b").B;\n',
      'const x: import("./b").B = 1 as never;\nexport const a = 1;\n',
      'type Holder = { value: import("./b").B };\nexport const a = 1;\n',
    ];
    for (const source of cases) {
      const files = new Map([
        ["lib/a.ts", source],
        ["lib/b.ts", 'import { a } from "./a";\nexport const b = 1;\n'],
      ]);
      const result = analyzeModuleGraph(files, [], todayIso());
      expect(result.runtimeCycles).toEqual([]);
      expect(result.typeOnlyCycles).toEqual([["lib/a.ts", "lib/b.ts"]]);
    }
  });

  it("fails api/components/contexts imports of pages", () => {
    const files = new Map([
      ["api/a.ts", 'import { page } from "../pages/audit/audit-page";\n'],
      ["components/a.tsx", 'import { page } from "../pages/audit/audit-page";\n'],
      ["contexts/a.ts", 'import { page } from "../pages/audit/audit-page";\n'],
      ["pages/audit/audit-page.tsx", "export const page = 1;\n"],
    ]);
    const result = analyzeModuleGraph(files, [], todayIso());
    expect(result.violations).toHaveLength(3);
    expect(result.violations.every((v) => v.rule === "layer-to-pages")).toBe(true);
  });

  it("fails pages importing another page but allows same-page imports", () => {
    const files = new Map([
      [
        "pages/audit/audit-page.tsx",
        'import { x } from "./helper";\nimport { y } from "../mcps/mcp-tools-dialog";\n',
      ],
      ["pages/audit/helper.ts", "export const x = 1;\n"],
      ["pages/mcps/mcp-tools-dialog.tsx", "export const y = 1;\n"],
    ]);
    const result = analyzeModuleGraph(files, [], todayIso());
    expect(result.violations).toEqual([
      expect.objectContaining({
        rule: "pages-cross-page",
        from: "pages/audit/audit-page.tsx",
        to: "pages/mcps/mcp-tools-dialog.tsx",
      }),
    ]);
  });

  it("excludes test files and src/test helpers from scanning", () => {
    const files = new Map([
      ["lib/a.test.ts", 'import { x } from "../api/client";\n'],
      ["test/helper.ts", 'import { x } from "../pages/audit/audit-page";\n'],
      ["api/client.ts", "export const x = 1;\n"],
    ]);
    const result = analyzeModuleGraph(files, [], todayIso());
    expect(result.violations).toEqual([]);
  });

  it("detects runtime cycles and reports type-only cycles separately", () => {
    const runtime = new Map([
      ["lib/a.ts", 'import { b } from "./b";\n'],
      ["lib/b.ts", 'import { a } from "./a";\n'],
    ]);
    const runtimeResult = analyzeModuleGraph(runtime, [], todayIso());
    expect(runtimeResult.runtimeCycles).toEqual([["lib/a.ts", "lib/b.ts"]]);
    expect(runtimeResult.typeOnlyCycles).toEqual([]);

    const typeOnly = new Map([
      ["lib/a.ts", 'import type { B } from "./b";\n'],
      ["lib/b.ts", 'import type { A } from "./a";\n'],
    ]);
    const typeOnlyResult = analyzeModuleGraph(typeOnly, [], todayIso());
    expect(typeOnlyResult.runtimeCycles).toEqual([]);
    expect(typeOnlyResult.typeOnlyCycles).toEqual([["lib/a.ts", "lib/b.ts"]]);
  });

  it("uses runtime-cycle allowlist entries only when they suppress a runtime cycle", () => {
    const files = new Map([
      ["lib/a.ts", 'import { b } from "./b";\n'],
      ["lib/b.ts", 'import { a } from "./a";\n'],
    ]);
    const entry: AllowlistEntry = {
      from: "lib/a.ts",
      to: "lib/b.ts",
      rule: "runtime-cycle",
      owner: "frontend",
      reason: "temporary cycle",
      removeBy: "2099-01-01",
    };
    const allowed = analyzeModuleGraph(files, [entry], "2026-12-25");
    expect(allowed.violations).toEqual([]);
    expect(allowed.runtimeCycles).toEqual([]);
    expect(allowed.typeOnlyCycles).toEqual([]);
    expect(allowed.staleAllowlist).toEqual([]);

    const nonCycle = new Map([
      ["lib/a.ts", 'import { b } from "./b";\n'],
      ["lib/b.ts", "export const b = 1;\n"],
    ]);
    const stale = analyzeModuleGraph(nonCycle, [entry], "2026-12-25");
    expect(stale.runtimeCycles).toEqual([]);
    expect(stale.staleAllowlist).toEqual([entry]);
  });

  it("rejects impossible allowlist calendar dates", () => {
    const base: AllowlistEntry = {
      from: "pages/audit/audit-page.tsx",
      to: "pages/mcps/mcp-tools-dialog.tsx",
      rule: "pages-cross-page",
      owner: "frontend",
      reason: "temporary reuse",
      removeBy: "2026-02-30",
    };
    for (const removeBy of ["2026-02-30", "2026-13-01", "2027-04-31"]) {
      const result = analyzeModuleGraph(new Map(), [{ ...base, removeBy }], "2026-01-01");
      expect(result.allowlistErrors).toEqual([
        expect.stringContaining("removeBy is not a valid date"),
      ]);
    }
  });

  it("suppresses allowed violations and rejects stale or invalid allowlist entries", () => {
    const files = new Map([
      ["pages/audit/audit-page.tsx", 'import { y } from "../mcps/mcp-tools-dialog";\n'],
      ["pages/mcps/mcp-tools-dialog.tsx", "export const y = 1;\n"],
    ]);
    const entry: AllowlistEntry = {
      from: "pages/audit/audit-page.tsx",
      to: "pages/mcps/mcp-tools-dialog.tsx",
      rule: "pages-cross-page",
      owner: "frontend",
      reason: "temporary reuse",
      removeBy: "2099-01-01",
    };
    const allowedResult = analyzeModuleGraph(files, [entry], "2026-12-25");
    expect(allowedResult.violations).toEqual([]);
    expect(allowedResult.staleAllowlist).toEqual([]);
    expect(allowedResult.allowlistErrors).toEqual([]);

    const staleResult = analyzeModuleGraph(new Map(), [entry], "2026-12-25");
    expect(staleResult.staleAllowlist).toEqual([entry]);

    const invalidResult = analyzeModuleGraph(
      files,
      [{ ...entry, reason: " ", removeBy: "2026-01-01", owner: "" }],
      "2026-12-25",
    );
    expect(invalidResult.violations).toEqual([]);
    expect(invalidResult.allowlistErrors).toEqual(
      expect.arrayContaining([
        expect.stringContaining("needs owner"),
        expect.stringContaining("needs reason"),
        expect.stringContaining("expired"),
      ]),
    );
  });
});
