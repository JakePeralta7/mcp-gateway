import * as DropdownMenu from "@radix-ui/react-dropdown-menu";
import { useNavigate } from "@tanstack/react-router";
import { Check, ChevronDown, Layers } from "lucide-react";
import { useWorkspace } from "../../contexts/workspace-context";

/** Workspace switcher shown only on workspace-scoped pages. */
export function WorkspaceSelector() {
  const navigate = useNavigate();
  const { workspaces, workspace, setWorkspace } = useWorkspace();

  if (workspaces.length === 0 || !workspace) return null;

  return (
    <DropdownMenu.Root>
      <DropdownMenu.Trigger asChild>
        <button className="focus-ring flex items-center gap-2 rounded-md px-2 py-1.5 text-sm font-medium text-fg hover:bg-bg-muted">
          <Layers className="h-4 w-4 text-fg-muted" />
          <span className="max-w-[200px] truncate">{workspace.name}</span>
          <ChevronDown className="h-3.5 w-3.5 text-fg-subtle" />
        </button>
      </DropdownMenu.Trigger>
      <DropdownMenu.Portal>
        <DropdownMenu.Content
          align="start"
          sideOffset={6}
          className="z-50 min-w-[200px] rounded-lg border border-border-default bg-bg-surface p-1 shadow-lg"
        >
          {workspaces.map((ws) => (
            <DropdownMenu.Item
              key={ws.id}
              onSelect={() => setWorkspace(ws.id)}
              className="focus-ring flex cursor-pointer items-center justify-between gap-2 rounded-md px-2.5 py-2 text-sm text-fg outline-none data-[highlighted]:bg-bg-muted"
            >
              <span className="truncate">{ws.name}</span>
              {ws.id === workspace.id ? <Check className="h-4 w-4 text-accent-600" /> : null}
            </DropdownMenu.Item>
          ))}
          <DropdownMenu.Separator className="my-1 h-px bg-border-default" />
          <DropdownMenu.Item
            onSelect={() => navigate({ to: "/workspaces" })}
            className="focus-ring flex cursor-pointer items-center gap-2 rounded-md px-2.5 py-2 text-sm text-fg outline-none data-[highlighted]:bg-bg-muted"
          >
            <Layers className="h-4 w-4 text-fg-muted" />
            Manage workspaces
          </DropdownMenu.Item>
        </DropdownMenu.Content>
      </DropdownMenu.Portal>
    </DropdownMenu.Root>
  );
}
