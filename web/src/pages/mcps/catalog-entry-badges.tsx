import { Badge } from "@ui/ui/Badge";
import { Database, Network, ShieldAlert, Terminal } from "lucide-react";
import type { AdminCatalogEntryOut, McpCatalogEntryOut } from "../../api/types";

/** Catalog metadata is only present on the admin catalog response. */
export type CatalogEntryWithMetadata = McpCatalogEntryOut &
  Partial<
    Pick<
      AdminCatalogEntryOut,
      "source" | "seed_hash" | "drifted" | "revision" | "updated_at" | "updated_by"
    >
  >;

/** The admin catalog entry behind a browse entry, when the viewer is an admin. */
export function catalogMetadata(entry: McpCatalogEntryOut): AdminCatalogEntryOut | null {
  return "source" in entry ? (entry as AdminCatalogEntryOut) : null;
}

/** Human-readable network tier for a catalog entry (never the raw secret-free name alone). */
export function networkTierLabel(entry: McpCatalogEntryOut): string {
  if (entry.disable_network) return "No network";
  const network = entry.network?.trim();
  if (!network) return entry.transport === "http" ? "Gateway network" : "No network";
  if (network === "none") return "No network";
  if (network === "egress") return "Egress network";
  if (network === "proxied") return "Proxied network";
  return network;
}

export function transportLabel(entry: McpCatalogEntryOut): string {
  if (entry.transport !== "http") return "stdio";
  const port = entry.container_port == null ? "?" : entry.container_port;
  const path = entry.path && entry.path !== "/mcp" ? ` ${entry.path}` : "";
  return `HTTP :${port}${path}`;
}

export function envCountLabel(entry: McpCatalogEntryOut): string {
  const count = entry.env?.length ?? 0;
  return `${count} env ${count === 1 ? "var" : "vars"}`;
}

/**
 * Shared catalog-entry signals: privilege, network tier, transport, env count,
 * persistence and (for admins) source/drift metadata. Never renders env
 * defaults or header values.
 */
export function CatalogEntryBadges({
  entry,
  className = "",
}: {
  entry: McpCatalogEntryOut;
  className?: string;
}) {
  const metadata = catalogMetadata(entry);
  return (
    <div className={`flex flex-wrap items-center gap-1.5 ${className}`}>
      {entry.high_privilege ? (
        <Badge
          variant="warning"
          title="Whole-MCP wildcard policy grants are rejected for high-privilege entries."
        >
          <ShieldAlert className="h-3 w-3" aria-hidden="true" />
          High privilege
        </Badge>
      ) : null}
      <Badge variant="neutral" title="Network tier">
        <Network className="h-3 w-3" aria-hidden="true" />
        {networkTierLabel(entry)}
      </Badge>
      <Badge variant="neutral" title="Transport">
        <Terminal className="h-3 w-3" aria-hidden="true" />
        {transportLabel(entry)}
      </Badge>
      <Badge variant="neutral">{envCountLabel(entry)}</Badge>
      <Badge variant={entry.persistent ? "warning" : "neutral"}>
        <Database className="h-3 w-3" aria-hidden="true" />
        {entry.persistent ? "persistent" : "ephemeral"}
      </Badge>
      {metadata ? (
        <Badge variant={metadata.source === "builtin" ? "info" : "neutral"}>
          {metadata.source === "builtin" ? "Builtin" : "Custom"}
        </Badge>
      ) : null}
      {metadata?.drifted ? (
        <Badge variant="warning" title="Edited from the shipped preset">
          Drifted
        </Badge>
      ) : null}
    </div>
  );
}

/** Security-relevant explanation shown next to high-privilege entries. */
export function HighPrivilegeWarning({
  entry,
  className = "",
}: {
  entry: McpCatalogEntryOut;
  className?: string;
}) {
  if (!entry.high_privilege) return null;
  return (
    <p className={`text-xs text-warning-700 ${className}`}>
      High privilege: whole-MCP wildcard policy grants are rejected. Grant specific tools or tool
      classes instead.
    </p>
  );
}
