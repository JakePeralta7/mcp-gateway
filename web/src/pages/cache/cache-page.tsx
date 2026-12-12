import { PageLayout } from "@ui/layout/PageLayout";
import { Button } from "@ui/ui/Button";
import { Card, CardBody, CardHeader } from "@ui/ui/Card";
import { ConfirmDialog } from "@ui/ui/ConfirmDialog";
import { StatCard } from "@ui/ui/StatCard";
import { Activity, Zap } from "lucide-react";
import { useState } from "react";
import { useCacheStats, useFlushCache, useWorkspaceRole } from "../../api/hooks";
import { useToast } from "../../components/ui/toast";
import { useWorkspace } from "../../contexts/workspace-context";
import { errorDetail } from "../../lib/utils";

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

  const error = cache.isError ? "Could not load cache statistics" : undefined;

  return (
    <PageLayout title="Cache" subtitle="Tool-call response cache">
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
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
            <StatCard
              label="Cached entries"
              value={cache.data?.entries ?? 0}
              icon={<Zap className="h-5 w-5" />}
              iconClassName="bg-accent-50 text-accent-600"
              loading={cache.isLoading}
              error={error}
              onRetry={() => cache.refetch()}
            />
            <StatCard
              label="Cache hits"
              value={cache.data?.hits ?? 0}
              icon={<Activity className="h-5 w-5" />}
              iconClassName="bg-success-50 text-success-600"
              loading={cache.isLoading}
              error={error}
              onRetry={() => cache.refetch()}
            />
            <StatCard
              label="Cache misses"
              value={cache.data?.misses ?? 0}
              icon={<Activity className="h-5 w-5" />}
              iconClassName="bg-danger-50 text-danger-600"
              loading={cache.isLoading}
              error={error}
              onRetry={() => cache.refetch()}
            />
          </div>
          <div className="flex items-center gap-2">
            {isAdmin ? (
              <Button
                variant="danger-outline"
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
    </PageLayout>
  );
}
