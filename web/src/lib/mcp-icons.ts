import iconAliases from "./mcp-icons.json";
import { MCP_FALLBACK_ICON, type McpIconName } from "./icons";

/**
 * Catalog keys are mapped explicitly in `mcp-icons.json`; `check:icons:coverage`
 * keeps that alias table in lockstep with the shipped catalog. The keyword
 * rules below are only a convenience for custom catalog entries added at
 * runtime.
 */
const CATALOG_ICON_ALIASES = iconAliases as Record<string, McpIconName>;

/**
 * Maps an MCP catalog key or display name to its vendored brand icon in the
 * shared `web/icons` submodule (sourced from
 * https://github.com/homarr-labs/dashboard-icons).
 */
export function getMcpIcon(key: string): McpIconName {
  const k = key.toLowerCase();
  if (k in CATALOG_ICON_ALIASES) return CATALOG_ICON_ALIASES[k]!;
  if (k.includes("github")) return "github";
  if (k.includes("gitlab")) return "gitlab";
  if (k.includes("gitea")) return "gitea";
  if (k.includes("forgejo")) return "forgejo";
  if (k.includes("postgres") || k.includes("pg")) return "postgres";
  if (k.includes("mysql") || k.includes("mariadb")) return "mysql";
  if (k.includes("sqlite")) return "sqlite";
  if (k.includes("mongodb") || k.includes("mongo")) return "mongodb";
  if (k.includes("redis")) return "redis";
  if (k.includes("elastic") || k.includes("opensearch")) return "elasticsearch";
  if (k.includes("clickhouse")) return "clickhouse";
  if (k.includes("supabase")) return "supabase";
  if (k.includes("truenas")) return "truenas";
  if (k.includes("minio")) return "minio";
  if (k.includes("s3")) return "s3";
  if (k.includes("aws")) return "aws";
  if (k.includes("docker")) return "docker";
  if (k.includes("duckduckgo") || k.includes("ddg")) return "duckduckgo";
  if (k.includes("searxng")) return "searxng";
  if (k.includes("huggingface") || k.includes("hugging-face")) return "huggingface";
  if (k.includes("playwright")) return "playwright";
  if (k.includes("youtube")) return "youtube";
  if (k.includes("kubernetes") || k.includes("k8s")) return "kubernetes";
  if (k.includes("kafka")) return "kafka";
  if (k.includes("openai") || k.includes("gpt")) return "openai";
  if (k.includes("anthropic") || k.includes("claude")) return "anthropic";
  if (k.includes("grafana")) return "grafana";
  if (k.includes("prometheus")) return "prometheus";
  if (k.includes("keycloak")) return "keycloak";
  if (k.includes("notion")) return "notion";
  if (k.includes("slack")) return "slack";
  if (k.includes("jira") || k.includes("confluence")) return "jira";
  if (k.includes("file") || k.includes("fs") || k.includes("filesystem")) return "folder";
  return MCP_FALLBACK_ICON;
}
