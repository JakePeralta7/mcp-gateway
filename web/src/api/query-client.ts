import { QueryClient } from "@tanstack/react-query";
import { shouldRetryQuery } from "./client";

/**
 * App-wide TanStack Query defaults (harmonized with Dispatch): queries retry
 * transient failures at most twice and never retry 4xx client errors (see
 * `shouldRetryQuery`); mutations never retry. Per-hook overrides where set
 * (e.g. `retry: false`, `staleTime: Infinity`) still win.
 */
export function createQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: {
        refetchOnWindowFocus: false,
        retry: shouldRetryQuery,
      },
      mutations: {
        retry: false,
      },
    },
  });
}
