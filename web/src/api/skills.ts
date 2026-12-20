import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { apiFetch } from "./client";
import { QUERY_KEYS } from "./query-keys";
import type {
  SkillCatalogEntryIn,
  SkillCatalogEntryOut,
  SkillCatalogListOut,
  SkillCatalogMutationOut,
  SkillCatalogReloadOut,
  SkillSourceIn,
  SkillSourceListOut,
  SkillSourceOut,
  SkillSourceRevisionsOut,
  SkillSourceSyncOut,
  SkillSourceUpdate,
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
  SkillSourceCredentialIn,
  SkillSourceIn,
  SkillSourceListOut,
  SkillSourceOut,
  SkillSourceRevisionOut,
  SkillSourceRevisionsOut,
  SkillSourceSyncOut,
  SkillSourceUpdate,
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

// --- Git-backed skill sources ---

export async function listSkillSources(signal?: AbortSignal): Promise<SkillSourceListOut> {
  return apiFetch("/api/admin/skills/sources", { signal });
}

export async function getSkillSource(id: number, signal?: AbortSignal): Promise<SkillSourceOut> {
  return apiFetch(`/api/admin/skills/sources/${id}`, { signal });
}

export async function createSkillSource(body: SkillSourceIn): Promise<SkillSourceOut> {
  return apiFetch("/api/admin/skills/sources", {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export async function updateSkillSource(
  id: number,
  body: SkillSourceUpdate,
): Promise<SkillSourceOut> {
  return apiFetch(`/api/admin/skills/sources/${id}`, {
    method: "PUT",
    body: JSON.stringify(body),
  });
}

export async function deleteSkillSource(id: number): Promise<void> {
  return apiFetch(`/api/admin/skills/sources/${id}`, { method: "DELETE" });
}

export async function syncSkillSource(id: number, apply?: boolean): Promise<SkillSourceSyncOut> {
  const query = apply === undefined ? "" : `?apply=${apply}`;
  return apiFetch(`/api/admin/skills/sources/${id}/sync${query}`, { method: "POST" });
}

export async function listSkillSourceRevisions(
  id: number,
  signal?: AbortSignal,
): Promise<SkillSourceRevisionsOut> {
  return apiFetch(`/api/admin/skills/sources/${id}/revisions`, { signal });
}

export async function applySkillSourceRevision(
  id: number,
  revisionId: number,
): Promise<SkillSourceSyncOut> {
  return apiFetch(`/api/admin/skills/sources/${id}/revisions/${revisionId}/apply`, {
    method: "POST",
  });
}

export async function rollbackSkillSource(
  id: number,
  revisionId: number,
): Promise<SkillSourceSyncOut> {
  return apiFetch(`/api/admin/skills/sources/${id}/rollback?revision_id=${revisionId}`, {
    method: "POST",
  });
}

export async function rotateSkillSourceCredential(
  id: number,
  credential: string,
): Promise<SkillSourceOut> {
  return apiFetch(`/api/admin/skills/sources/${id}/rotate-credential`, {
    method: "POST",
    body: JSON.stringify({ credential }),
  });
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

// --- Git-backed skill source hooks ---

export function useSkillSources() {
  return useQuery({
    queryKey: QUERY_KEYS.skillSources,
    queryFn: ({ signal }) => listSkillSources(signal),
    retry: false,
  });
}

export function useSkillSource(id: number | null) {
  return useQuery({
    queryKey: id == null ? QUERY_KEYS.skillSourceNone : QUERY_KEYS.skillSource(id),
    queryFn: ({ signal }) => getSkillSource(id as number, signal),
    enabled: id != null,
    retry: false,
  });
}

export function useSkillSourceRevisions(id: number | null) {
  return useQuery({
    queryKey:
      id == null ? QUERY_KEYS.skillSourceRevisionsNone : QUERY_KEYS.skillSourceRevisions(id),
    queryFn: ({ signal }) => listSkillSourceRevisions(id as number, signal),
    enabled: id != null,
    retry: false,
  });
}

function useInvalidateSkillSources() {
  const client = useQueryClient();
  return (id?: number) => {
    void client.invalidateQueries({ queryKey: QUERY_KEYS.skillSources });
    if (id !== undefined) {
      void client.invalidateQueries({ queryKey: QUERY_KEYS.skillSource(id) });
      void client.invalidateQueries({ queryKey: QUERY_KEYS.skillSourceRevisions(id) });
    }
    void client.invalidateQueries({ queryKey: QUERY_KEYS.skillCatalog });
  };
}

export function useCreateSkillSource() {
  const invalidate = useInvalidateSkillSources();
  return useMutation({
    mutationFn: createSkillSource,
    onSuccess: (row) => invalidate(row.id),
  });
}

export function useUpdateSkillSource() {
  const invalidate = useInvalidateSkillSources();
  return useMutation({
    mutationFn: ({ id, body }: { id: number; body: SkillSourceUpdate }) =>
      updateSkillSource(id, body),
    onSuccess: (row) => invalidate(row.id),
  });
}

export function useDeleteSkillSource() {
  const invalidate = useInvalidateSkillSources();
  return useMutation({
    mutationFn: ({ id }: { id: number }) => deleteSkillSource(id),
    onSuccess: (_data, { id }) => invalidate(id),
  });
}

export function useSyncSkillSource() {
  const invalidate = useInvalidateSkillSources();
  return useMutation({
    mutationFn: ({ id, apply }: { id: number; apply?: boolean }) => syncSkillSource(id, apply),
    onSuccess: (_data, { id }) => invalidate(id),
  });
}

export function useApplySkillSourceRevision() {
  const invalidate = useInvalidateSkillSources();
  return useMutation({
    mutationFn: ({ id, revisionId }: { id: number; revisionId: number }) =>
      applySkillSourceRevision(id, revisionId),
    onSuccess: (_data, { id }) => invalidate(id),
  });
}

export function useRollbackSkillSource() {
  const invalidate = useInvalidateSkillSources();
  return useMutation({
    mutationFn: ({ id, revisionId }: { id: number; revisionId: number }) =>
      rollbackSkillSource(id, revisionId),
    onSuccess: (_data, { id }) => invalidate(id),
  });
}

export function useRotateSkillSourceCredential() {
  const invalidate = useInvalidateSkillSources();
  return useMutation({
    mutationFn: ({ id, credential }: { id: number; credential: string }) =>
      rotateSkillSourceCredential(id, credential),
    onSuccess: (row) => invalidate(row.id),
  });
}
