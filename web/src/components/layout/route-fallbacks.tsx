import { Link } from "@tanstack/react-router";
import { Button } from "@ui/ui/Button";
import { EmptyState } from "@ui/ui/EmptyState";
import { LoadingSpinner } from "@ui/ui/LoadingSpinner";
import { Compass } from "lucide-react";

/** Router-wide fallback for unmatched URLs. */
export function RouteNotFound() {
  return (
    <div className="flex min-h-75 items-center justify-center p-8">
      <EmptyState
        icon={<Compass size={24} aria-hidden />}
        title="Page not found"
        description="The page you're looking for doesn't exist or was moved."
        action={
          <Button asChild variant="secondary" size="sm">
            <Link to="/">Go to dashboard</Link>
          </Button>
        }
      />
    </div>
  );
}

/** Router-wide fallback while a lazy route chunk or loader is pending. */
export function RoutePending() {
  return <LoadingSpinner label="Loading page…" />;
}
