import { useQuery } from "@tanstack/react-query";
import { createContext, type ReactNode, useContext, useEffect, useMemo, useState } from "react";
import { listMyWorkspaces, listWorkspaces } from "../api/endpoints";
import { useMe } from "../api/hooks";
import { QUERY_KEYS } from "../api/query-keys";
import type { WorkspaceOut } from "../api/types";

const STORAGE_KEY = "mcp-gateway:workspace";

interface WorkspaceContextValue {
  workspaces: WorkspaceOut[];
  workspace: WorkspaceOut | null;
  isLoading: boolean;
  setWorkspace: (id: number) => void;
}

const WorkspaceContext = createContext<WorkspaceContextValue | null>(null);

export function WorkspaceProvider({ children }: { children: ReactNode }) {
  const me = useMe();
  const isAdmin = me.data?.role === "admin";

  const { data, isLoading } = useQuery({
    queryKey: isAdmin ? QUERY_KEYS.workspaces : QUERY_KEYS.myWorkspaces,
    queryFn: ({ signal }) => (isAdmin ? listWorkspaces(signal) : listMyWorkspaces(signal)),
    enabled: me.data != null,
  });

  const [selectedId, setSelectedId] = useState<number | null>(() => {
    const raw = localStorage.getItem(STORAGE_KEY);
    return raw ? Number(raw) : null;
  });

  const workspaces = data ?? [];

  const workspace = useMemo(
    () => workspaces.find((w) => w.id === selectedId) ?? workspaces[0] ?? null,
    [workspaces, selectedId],
  );

  useEffect(() => {
    if (workspace) {
      localStorage.setItem(STORAGE_KEY, String(workspace.id));
    }
  }, [workspace]);

  const setWorkspace = (id: number) => setSelectedId(id);

  return (
    <WorkspaceContext.Provider value={{ workspaces, workspace, isLoading, setWorkspace }}>
      {children}
    </WorkspaceContext.Provider>
  );
}

export function useWorkspace() {
  const ctx = useContext(WorkspaceContext);
  if (!ctx) throw new Error("useWorkspace must be used within WorkspaceProvider");
  return ctx;
}
