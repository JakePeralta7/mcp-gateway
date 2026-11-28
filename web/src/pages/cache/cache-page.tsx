import { Activity, Zap } from "lucide-react";
import { useCacheStats, useFlushCache, useWorkspaceRole } from "../../api/hooks";
import { Button } from "@ui";
import { Card, CardBody, CardHeader } from "@ui";
import { ConfirmDialog } from "@ui";
import { Loading } from "@ui";
import { ApiErrorView } from "@ui";
import { useToast } from "../../components/ui/toast";
import { errorDetail } from "../../lib/utils";
import { PageHeader } from "@ui";
import { useWorkspace } from "../../contexts/workspace-context";
import { useState } from "react";

export function CachePage() {
  const { workspace } = useWorkspace();
  const { isAdmin } = useWorkspaceRole(workspace?.id);
  const { toast } = useToast();
  const cache = useCacheStats(workspace?.id);
  const flush = useFlushCache(workspace?.id);
  const [confirmOpen, setConfirmOpen] = useState(false);

  const onFlush = async () => {
    try {
      const res = await flush.mutateAsync();
      toast("success", "Cache flushed", `${res.cleared} entries flushed`);
      setConfirmOpen(false);
    } catch (err) {
      toast("error", "Flush failed", errorDetail(err));
    }
  };

  return (
    <div className="mx-auto flex max-w-4xl flex-col gap-6">
      <PageHeader title="Cache" description="Tool-call response cache" />

      <Card>
        <CardHeader
          title="Cache statistics"
          description={
            workspace
              ? `Identical tool calls with matching arguments can be served from cache (workspace: ${workspace.name}).`
              : "Identical tool calls with matching arguments can be served from cache."
          }
        />
        <CardBody className="flex flex-col gap-6">
          {cache.isLoading ? (
            <Loading label="Loading cache statistics…" />
          ) : cache.isError ? (
            <ApiErrorView
              error={cache.error}
              title="Could not load cache statistics"
              onRetry={() => cache.refetch()}
            />
          ) : (
            <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
              <div className="flex items-center gap-4">
                <div className="flex h-12 w-12 items-center justify-center rounded-lg bg-accent-50 text-accent-600">
                  <Zap className="h-6 w-6" />
                </div>
                <div>
                  <p className="text-3xl font-semibold text-fg">{cache.data?.entries}</p>
                  <p className="text-sm text-fg-muted">cached entries</p>
                </div>
              </div>
              <div className="flex items-center gap-4">
                <div className="flex h-12 w-12 items-center justify-center rounded-lg bg-success-50 text-success-600">
                  <Activity className="h-6 w-6" />
                </div>
                <div>
                  <p className="text-3xl font-semibold text-fg">{cache.data?.hits}</p>
                  <p className="text-sm text-fg-muted">cache hits</p>
                </div>
              </div>
              <div className="flex items-center gap-4">
                <div className="flex h-12 w-12 items-center justify-center rounded-lg bg-danger-50 text-danger-600">
                  <Activity className="h-6 w-6" />
                </div>
                <div>
                  <p className="text-3xl font-semibold text-fg">{cache.data?.misses}</p>
                  <p className="text-sm text-fg-muted">cache misses</p>
                </div>
              </div>
            </div>
          )}
          <div className="flex items-center gap-2">
            {isAdmin ? (
              <Button
                variant="danger"
                onClick={() => setConfirmOpen(true)}
                loading={flush.isPending}
              >
                Flush cache
              </Button>
            ) : null}
            <Button variant="secondary" onClick={() => cache.refetch()}>
              Refresh
            </Button>
          </div>
        </CardBody>
      </Card>

      {isAdmin ? (
        <ConfirmDialog
          open={confirmOpen}
          onOpenChange={setConfirmOpen}
          title="Flush the cache?"
          description={
            workspace
              ? `All cached tool responses for ${workspace.name} will be cleared. Agents will need to call tools again.`
              : "All cached tool responses will be cleared. Agents will need to call tools again."
          }
          confirmLabel="Flush cache"
          loading={flush.isPending}
          onConfirm={onFlush}
        />
      ) : null}
    </div>
  );
}
