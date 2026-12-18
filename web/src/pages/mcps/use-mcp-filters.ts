import { useNavigate, useSearch } from "@tanstack/react-router";
import { useMemo } from "react";
import type { McpOut } from "../../api/types";
import type {
  ConfiguredMcpSearch,
  McpEnabledFilter,
  McpHealthFilter,
  McpSortKey,
} from "../../lib/route-search";
import {
  attentionRank,
  effectiveStatus,
  isConnected,
  isRetrying,
  needsAttention,
} from "./mcp-health";

export function useMcpFilters(rows: McpOut[]): {
  query: string;
  healthFilter: McpHealthFilter;
  enabledFilter: McpEnabledFilter;
  sortKey: McpSortKey;
  updateSearch: (next: Partial<ConfiguredMcpSearch>, replace?: boolean) => void;
  clearFilters: () => void;
  hasActiveFilters: boolean;
  stats: {
    total: number;
    attention: number;
    retrying: number;
    connected: number;
    disabled: number;
  };
  filtered: McpOut[];
} {
  // Search text + filters + sort are URL state, derived on every render.
  // Absent params render the old useState defaults with no mount writes.

  const navigate = useNavigate();
  const search = useSearch({ from: "/protected/mcps/configured" });
  const query = search.q ?? "";
  const healthFilter: McpHealthFilter = search.health ?? "all";
  const enabledFilter: McpEnabledFilter = search.enabled ?? "all";
  const sortKey: McpSortKey = search.sort ?? "attention";
  const updateSearch = (next: Partial<ConfiguredMcpSearch>, replace = false) => {
    void navigate({
      to: "/mcps/configured",
      replace,
      search: (prev) => ({ ...prev, ...next }),
    });
  };

  const stats = useMemo(() => {
    const total = rows.length;
    const attention = rows.filter(needsAttention).length;
    const retrying = rows.filter(isRetrying).length;
    const connected = rows.filter((m) => m.enabled && isConnected(m)).length;
    const disabled = rows.filter((m) => !m.enabled).length;
    return { total, attention, retrying, connected, disabled };
  }, [rows]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    let list = rows.filter((m) => {
      if (q) {
        const hay = [
          m.name,
          m.description ?? "",
          m.catalog_key ?? "",
          m.endpoint ?? "",
          m.diagnostic?.code ?? "",
          m.diagnostic?.message ?? "",
          m.error ?? "",
        ]
          .join(" ")
          .toLowerCase();
        if (!hay.includes(q)) return false;
      }
      if (enabledFilter === "enabled" && !m.enabled) return false;
      if (enabledFilter === "disabled" && m.enabled) return false;
      if (healthFilter === "needs_attention" && !needsAttention(m)) return false;
      if (healthFilter === "connected" && !(m.enabled && isConnected(m))) return false;
      if (healthFilter === "disabled" && m.enabled) return false;
      if (healthFilter === "retrying" && !isRetrying(m)) return false;
      return true;
    });

    const cmp = (a: McpOut, b: McpOut) => {
      switch (sortKey) {
        case "name":
          return a.name.localeCompare(b.name);
        case "status":
          return (
            effectiveStatus(a).localeCompare(effectiveStatus(b)) || a.name.localeCompare(b.name)
          );
        case "tools":
          return (b.tool_count ?? 0) - (a.tool_count ?? 0) || a.name.localeCompare(b.name);
        case "last_seen":
          return (b.last_seen ?? 0) - (a.last_seen ?? 0) || a.name.localeCompare(b.name);
        case "enabled":
          return Number(b.enabled) - Number(a.enabled) || a.name.localeCompare(b.name);
        default:
          return attentionRank(a) - attentionRank(b) || a.name.localeCompare(b.name);
      }
    };
    list = [...list].sort(cmp);
    return list;
  }, [rows, query, healthFilter, enabledFilter, sortKey]);

  const hasActiveFilters =
    Boolean(query.trim()) || healthFilter !== "all" || enabledFilter !== "all";

  const clearFilters = () => updateSearch({ q: undefined, health: "all", enabled: "all" });

  return {
    query,
    healthFilter,
    enabledFilter,
    sortKey,
    updateSearch,
    clearFilters,
    hasActiveFilters,
    stats,
    filtered,
  };
}
