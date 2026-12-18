import { useQuery } from "@tanstack/react-query";
import * as api from "./endpoints";
import { QUERY_KEYS } from "./query-keys";

/**
 * Current user. Kept outside the hooks barrel so React contexts can depend on
 * it without importing the whole query layer (workspace-context <-> hooks.ts).
 */
export function useMe() {
  return useQuery({
    queryKey: QUERY_KEYS.me,
    queryFn: ({ signal }) => api.me(signal),
    staleTime: 30_000,
  });
}
