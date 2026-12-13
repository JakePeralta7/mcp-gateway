import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider } from "@tanstack/react-router";
import { ThemedToaster } from "@ui/adapters/themed-sonner";
import { ErrorBoundary } from "@ui/ui/ErrorBoundary";
import { router } from "./router";

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      refetchOnWindowFocus: false,
      retry: 1,
    },
  },
});

export function App() {
  // Outermost boundary: catches router/provider failures before the router
  // exists. It sits outside RouterProvider, so it cannot key by pathname;
  // reset-on-navigation is handled app-side by the pathname-keyed boundary
  // in RootGate (and the shells), which lives inside the router.
  return (
    <ErrorBoundary>
      <QueryClientProvider client={queryClient}>
        <RouterProvider router={router} />
        <ThemedToaster position="bottom-right" storageKey="mcp-gateway:theme" />
      </QueryClientProvider>
    </ErrorBoundary>
  );
}
