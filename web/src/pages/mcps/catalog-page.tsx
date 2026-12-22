import { Button } from "@ui/ui/Button";
import { Plus } from "lucide-react";
import { useState } from "react";
import { useMcpCatalog, useWorkspaceRole } from "../../api/hooks";
import { RoleNotice } from "../../components/ui/role-notice";
import { useWorkspace } from "../../contexts/workspace-context";
import { CatalogBrowser } from "./catalog-browser";
import { McpFormDialog } from "./mcp-form-dialog";

export function CatalogPage() {
  const { workspace } = useWorkspace();
  const { isAdmin, ready } = useWorkspaceRole(workspace?.id);
  const catalog = useMcpCatalog(workspace?.id);

  const [createOpen, setCreateOpen] = useState(false);
  const [selectedPresetKey, setSelectedPresetKey] = useState<string | undefined>();

  return (
    <>
      {ready && !isAdmin ? (
        <div className="mb-6">
          <RoleNotice title="Read-only catalog">
            You can browse available MCPs, but adding one to this workspace requires the superadmin
            role. Ask a superadmin if you need an MCP added.
          </RoleNotice>
        </div>
      ) : null}

      {isAdmin ? (
        <>
          <div className="mb-6 flex items-center justify-between">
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
        error={catalog.error}
        onRetry={() => catalog.refetch()}
        onSelectPreset={
          isAdmin
            ? (key) => {
                setSelectedPresetKey(key);
                setCreateOpen(true);
              }
            : undefined
        }
      />
    </>
  );
}
