/**
 * Icon registry.
 *
 * `ui` and `brand` icons are hand-authored SVGs drawn with `currentColor`, so
 * they are inlined and follow the active theme.
 *
 * `mcp` icons are vendored from https://github.com/homarr-labs/dashboard-icons.
 * They keep their original multi-color artwork and are loaded through <img>,
 * which isolates the `style`/`id` blocks some of those files carry and lets the
 * browser cache them.
 *
 * Every SVG lives in the shared `web/icons` submodule with a globally unique
 * filename and is served from the root. Adding an icon means adding the file to
 * that repo and its name here; `pnpm check:icons:canonical` verifies the registry
 * and the files agree, while `pnpm check:icons` validates literal Icon usage.
 */

export const UI_ICONS = [
  "agent",
  "audit",
  "cache",
  "database",
  "lock",
  "policy",
  "server",
  "shield",
  "tool",
  "workspace",
] as const;

export const MCP_ICONS = [
  "anthropic",
  "aws",
  "clickhouse",
  "docker",
  "duckduckgo",
  "elasticsearch",
  "folder",
  "forgejo",
  "generic",
  "gitea",
  "github",
  "gitlab",
  "grafana",
  "huggingface",
  "jira",
  "kafka",
  "keycloak",
  "kubernetes",
  "minio",
  "mongodb",
  "mysql",
  "notion",
  "openai",
  "playwright",
  "postgres",
  "prometheus",
  "redis",
  "s3",
  "searxng",
  "slack",
  "sqlite",
  "supabase",
  "truenas",
  "youtube",
] as const;

export const BRAND_ICONS = ["favicon", "logo", "logo-mark"] as const;

/** Footer repository link icon, shared with Ampy3's sidebar. */
export const REPOSITORY_ICON_URL = "/github.svg";
export const REPOSITORY_ICON_DARK_URL = "/github-light.svg";

export type UiIconName = (typeof UI_ICONS)[number];
export type McpIconName = (typeof MCP_ICONS)[number];
export type BrandIconName = (typeof BRAND_ICONS)[number];
export type IconCategory = "ui" | "mcp" | "brand";

/** Icon shown when an MCP logo file is missing. */
export const MCP_FALLBACK_ICON: McpIconName = "generic";

/**
 * Homarr's `-light` suffix is inconsistent (`notion-light` is the *dark* glyph),
 * so map the two themes explicitly instead of deriving the filename.
 */
const MCP_THEME_FILES: Partial<Record<McpIconName, { light: string; dark: string }>> = {
  aws: { light: "aws", dark: "aws-light" },
  github: { light: "github", dark: "github-light" },
  kafka: { light: "kafka", dark: "kafka-light" },
  minio: { light: "minio", dark: "minio-light" },
  mysql: { light: "mysql", dark: "mysql-light" },
  notion: { light: "notion-light", dark: "notion" },
  openai: { light: "openai", dark: "openai-light" },
};

/** Filename (without `.svg`) of an MCP logo for the given theme. */
export function mcpIconFile(name: McpIconName, dark: boolean): string {
  const themed = MCP_THEME_FILES[name];
  if (!themed) return name;
  return dark ? themed.dark : themed.light;
}

export function mcpIconUrl(name: McpIconName, dark: boolean): string {
  return `/${mcpIconFile(name, dark)}.svg`;
}

export function uiIconUrl(_category: "ui" | "brand", name: string): string {
  return `/${name}.svg`;
}
