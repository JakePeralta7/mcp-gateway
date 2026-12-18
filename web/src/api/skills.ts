import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { apiFetch } from "./client";
import { QUERY_KEYS } from "./query-keys";
import type {
  SkillCatalogEntryIn,
  SkillCatalogEntryOut,
  SkillCatalogListOut,
  SkillCatalogMutationOut,
  SkillCatalogReloadOut,
} from "./types";

// Wire shapes are generated aliases (see ./types); re-exported here so the
// historical `../../api/skills` import sites keep working unchanged.
export type {
  SkillCatalogEntryIn,
  SkillCatalogEntryOut,
  SkillCatalogListOut,
  SkillCatalogMutationOut,
  SkillCatalogOut,
  SkillCatalogReloadOut,
  SkillFileIn,
  SkillFileOut,
} from "./types";

interface RevisionedArgs {
  expectedRevision: number;
}

interface SaveArgs extends RevisionedArgs {
  body: SkillCatalogEntryIn;
}

interface EntryArgs extends RevisionedArgs {
  id: number;
}

function revisionQuery(expectedRevision: number): string {
  return `expected_revision=${expectedRevision}`;
}

export async function listSkillCatalog(signal?: AbortSignal): Promise<SkillCatalogListOut> {
  return apiFetch("/api/admin/skills", { signal });
}

export async function getSkillCatalogEntry(
  id: number,
  signal?: AbortSignal,
): Promise<SkillCatalogEntryOut> {
  return apiFetch(`/api/admin/skills/${id}`, { signal });
}

export async function createSkillCatalogEntry(
  body: SkillCatalogEntryIn,
  expectedRevision: number,
): Promise<SkillCatalogMutationOut> {
  return apiFetch(`/api/admin/skills?${revisionQuery(expectedRevision)}`, {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export async function updateSkillCatalogEntry(
  id: number,
  body: SkillCatalogEntryIn,
  expectedRevision: number,
): Promise<SkillCatalogMutationOut> {
  return apiFetch(`/api/admin/skills/${id}?${revisionQuery(expectedRevision)}`, {
    method: "PUT",
    body: JSON.stringify(body),
  });
}

export async function deleteSkillCatalogEntry(id: number, expectedRevision: number): Promise<void> {
  return apiFetch(`/api/admin/skills/${id}?${revisionQuery(expectedRevision)}`, {
    method: "DELETE",
  });
}

export async function rotateSkillCatalogToken(
  id: number,
  expectedRevision: number,
): Promise<SkillCatalogMutationOut> {
  return apiFetch(`/api/admin/skills/${id}/rotate-token?${revisionQuery(expectedRevision)}`, {
    method: "POST",
  });
}

export async function reloadSkillCatalog(): Promise<SkillCatalogReloadOut> {
  return apiFetch("/api/admin/skills/reload", { method: "POST" });
}

export function useSkillCatalog() {
  return useQuery({
    queryKey: QUERY_KEYS.skillCatalog,
    queryFn: ({ signal }) => listSkillCatalog(signal),
    retry: false,
  });
}

function useInvalidateSkillCatalog() {
  const client = useQueryClient();
  return () => client.invalidateQueries({ queryKey: QUERY_KEYS.skillCatalog });
}

export function useCreateSkillCatalogEntry() {
  const invalidate = useInvalidateSkillCatalog();
  return useMutation({
    mutationFn: ({ body, expectedRevision }: SaveArgs) =>
      createSkillCatalogEntry(body, expectedRevision),
    onSuccess: invalidate,
  });
}

export function useUpdateSkillCatalogEntry() {
  const invalidate = useInvalidateSkillCatalog();
  return useMutation({
    mutationFn: ({ id, body, expectedRevision }: SaveArgs & { id: number }) =>
      updateSkillCatalogEntry(id, body, expectedRevision),
    onSuccess: invalidate,
  });
}

export function useDeleteSkillCatalogEntry() {
  const invalidate = useInvalidateSkillCatalog();
  return useMutation({
    mutationFn: ({ id, expectedRevision }: EntryArgs) =>
      deleteSkillCatalogEntry(id, expectedRevision),
    onSuccess: invalidate,
  });
}

export function useRotateSkillCatalogToken() {
  const invalidate = useInvalidateSkillCatalog();
  return useMutation({
    mutationFn: ({ id, expectedRevision }: EntryArgs) =>
      rotateSkillCatalogToken(id, expectedRevision),
    onSuccess: invalidate,
  });
}

export function useReloadSkillCatalog() {
  const invalidate = useInvalidateSkillCatalog();
  return useMutation({
    mutationFn: reloadSkillCatalog,
    onSuccess: invalidate,
  });
}
