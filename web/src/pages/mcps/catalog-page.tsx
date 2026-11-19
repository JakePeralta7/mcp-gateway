import { Plus } from "lucide-react";
import { useState } from "react";
import { useMcpCatalog, useWorkspaceRole } from "../../api/hooks";
import { useWorkspace } from "../../contexts/workspace-context";
import { Button } from "../../components/ui/button";
import { CatalogBrowser } from "./catalog-browser";
import { McpFormDialog } from "./mcp-form-dialog";

export function CatalogPage() {
  const { workspace } = useWorkspace();
  const { isAdmin } = useWorkspaceRole(workspace?.id);
  const catalog = useMcpCatalog();

  const [createOpen, setCreateOpen] = useState(false);
  const [selectedPresetKey, setSelectedPresetKey] = useState<string | undefined>();

  return (
    <div className="flex flex-col gap-6">
      {isAdmin ? (
        <>
          <div className="flex items-center justify-between">
            <Button
              onClick={() => {
                setSelectedPresetKey(undefined);
                setCreateOpen(true);
              }}
            >
              <Plus className="h-4 w-4" />
              Add MCP
            </Button>
          </div>

          <McpFormDialog
            open={createOpen}
            onOpenChange={(open) => {
              setCreateOpen(open);
              if (!open) {
                setSelectedPresetKey(undefined);
              }
            }}
            initialCatalogKey={selectedPresetKey}
            onSaved={() => {}}
          />
        </>
      ) : null}

      <CatalogBrowser
        entries={catalog.data}
        loading={catalog.isLoading}
        onSelectPreset={
          isAdmin
            ? (key) => {
                setSelectedPresetKey(key);
                setCreateOpen(true);
              }
            : undefined
        }
      />
    </div>
  );
}
