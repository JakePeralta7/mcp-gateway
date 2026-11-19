import { useState, useEffect } from "react";

export interface SavedQuery {
  id: string;
  name: string;
  query: string;
  createdAt: number;
}

const STORAGE_KEY = "audit_saved_queries";

function persistCustomQueries(queries: SavedQuery[]): void {
  const customOnly = queries.filter((q) => !DEFAULT_QUERIES.some((dq) => dq.id === q.id));
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(customOnly));
  } catch {
    // Persistence is best-effort (private mode / quota); in-memory state still works.
  }
}

const DEFAULT_QUERIES: SavedQuery[] = [
  {
    id: "all",
    name: "All Logs",
    query: "SELECT * FROM audit_logs ORDER BY ts DESC LIMIT 500",
    createdAt: 0,
  },
  {
    id: "errors",
    name: "Errors",
    query: "SELECT * FROM audit_logs WHERE severity = 'error' ORDER BY ts DESC LIMIT 500",
    createdAt: 0,
  },
  {
    id: "warnings_errors",
    name: "Warnings & Errors",
    query:
      "SELECT * FROM audit_logs WHERE severity IN ('warning', 'error') ORDER BY ts DESC LIMIT 500",
    createdAt: 0,
  },
  {
    id: "tool_activity",
    name: "Tool Activity",
    query: "SELECT * FROM audit_logs WHERE dataset = 'tool_activity' ORDER BY ts DESC LIMIT 500",
    createdAt: 0,
  },
  {
    id: "slow_tools",
    name: "Slow Tool Calls",
    query:
      "SELECT * FROM audit_logs WHERE dataset = 'tool_activity' AND duration_ms >= 5000 ORDER BY duration_ms DESC LIMIT 500",
    createdAt: 0,
  },
  {
    id: "denied_calls",
    name: "Denied Tool Calls",
    query:
      "SELECT * FROM audit_logs WHERE dataset = 'tool_activity' AND action IN ('deny', 'unavailable') ORDER BY ts DESC LIMIT 500",
    createdAt: 0,
  },
  {
    id: "authentication",
    name: "Authentication",
    query: "SELECT * FROM audit_logs WHERE dataset = 'authentication' ORDER BY ts DESC LIMIT 500",
    createdAt: 0,
  },
  {
    id: "config_changes",
    name: "Config Changes",
    query:
      "SELECT * FROM audit_logs WHERE dataset IN ('agent_change', 'policy_change', 'workspace_change', 'mcp_change', 'configuration_change') ORDER BY ts DESC LIMIT 500",
    createdAt: 0,
  },
  {
    id: "mcp_operations",
    name: "MCP Operations",
    query: "SELECT * FROM audit_logs WHERE dataset = 'mcp_operation' ORDER BY ts DESC LIMIT 500",
    createdAt: 0,
  },
  {
    id: "approvals",
    name: "Approvals",
    query:
      "SELECT * FROM audit_logs WHERE dataset = 'approval_decision' ORDER BY ts DESC LIMIT 500",
    createdAt: 0,
  },
  {
    id: "cache_operations",
    name: "Cache Operations",
    query: "SELECT * FROM audit_logs WHERE dataset = 'cache_operation' ORDER BY ts DESC LIMIT 500",
    createdAt: 0,
  },
];

export function isDefaultSavedQuery(id: string): boolean {
  return DEFAULT_QUERIES.some((query) => query.id === id);
}

export function useSavedQueries() {
  const [queries, setQueries] = useState<SavedQuery[]>([]);
  const [isInitialized, setIsInitialized] = useState(false);

  // Load from localStorage on mount
  useEffect(() => {
    try {
      const stored = localStorage.getItem(STORAGE_KEY);
      if (stored) {
        const parsed = JSON.parse(stored) as SavedQuery[];
        setQueries([...DEFAULT_QUERIES, ...parsed]);
      } else {
        setQueries(DEFAULT_QUERIES);
      }
    } catch {
      setQueries(DEFAULT_QUERIES);
    }
    setIsInitialized(true);
  }, []);

  const saveQuery = (name: string, query: string) => {
    const newQuery: SavedQuery = {
      id: `custom_${Date.now()}`,
      name,
      query,
      createdAt: Date.now(),
    };
    const updated = [...queries, newQuery];
    setQueries(updated);

    // Persist custom queries only (exclude defaults)
    persistCustomQueries(updated);
  };

  const deleteQuery = (id: string) => {
    // Can only delete custom queries, not defaults
    if (DEFAULT_QUERIES.some((q) => q.id === id)) {
      return;
    }

    const updated = queries.filter((q) => q.id !== id);
    setQueries(updated);

    persistCustomQueries(updated);
  };

  const renameQuery = (id: string, newName: string) => {
    // Can only rename custom queries, not defaults
    if (DEFAULT_QUERIES.some((q) => q.id === id)) {
      return;
    }

    const updated = queries.map((q) => (q.id === id ? { ...q, name: newName } : q));
    setQueries(updated);

    persistCustomQueries(updated);
  };

  return {
    queries,
    isInitialized,
    saveQuery,
    deleteQuery,
    renameQuery,
  };
}
