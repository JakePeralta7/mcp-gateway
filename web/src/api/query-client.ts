/**
 * Import home for the app's TanStack Query client. The fleet defaults and the
 * retry predicate live in `@jakeperalta7/ui-components/lib/query-client`;
 * the gateway has no override (no gcTime or special global query options).
 */
export {
  createQueryClient,
  shouldRetryQuery,
} from "@jakeperalta7/ui-components/lib/query-client";
