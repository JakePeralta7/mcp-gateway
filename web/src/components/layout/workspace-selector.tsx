import { useNavigate } from "@tanstack/react-router";
import { Menu, MenuContent, MenuItem, MenuSeparator, MenuTrigger } from "@ui/ui/Menu";
import { Check, ChevronDown, Layers } from "lucide-react";
import { useWorkspace } from "../../contexts/workspace-context";

/** Workspace switcher shown only on workspace-scoped pages. */
export function WorkspaceSelector() {
  const navigate = useNavigate();
  const { workspaces, workspace, setWorkspace } = useWorkspace();

  if (workspaces.length === 0 || !workspace) return null;

  return (
    <Menu>
      <MenuTrigger asChild>
        <button
          type="button"
          className="focus-ring flex items-center gap-2 rounded-md px-2 py-1.5 text-sm font-medium text-fg hover:bg-bg-muted"
        >
          <Layers className="h-4 w-4 text-fg-muted" />
          <span className="max-w-52 truncate">{workspace.name}</span>
          <ChevronDown className="h-3.5 w-3.5 text-fg-subtle" />
        </button>
      </MenuTrigger>
      <MenuContent align="start" sideOffset={6} className="min-w-52">
        {workspaces.map((ws) => (
          <MenuItem key={ws.id} onSelect={() => setWorkspace(ws.id)}>
            <span className="truncate">{ws.name}</span>
            {ws.id === workspace.id ? <Check className="ml-auto h-4 w-4 text-accent-600" /> : null}
          </MenuItem>
        ))}
        <MenuSeparator />
        <MenuItem onSelect={() => navigate({ to: "/workspaces" })}>
          <Layers className="h-4 w-4 text-fg-muted" />
          Manage workspaces
        </MenuItem>
      </MenuContent>
    </Menu>
  );
}
