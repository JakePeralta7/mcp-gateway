import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { apiFetch } from "./client";
import { QUERY_KEYS } from "./query-keys";

/** A file advertised in an HTTP skill catalog (manifest is served separately). */
export interface SkillFileOut {
  path: string;
  content: string;
  digest: string;
  size: number;
}

/** Writable file row. GET-only digest/size are ignored by the API. */
export interface SkillFileIn {
  path: string;
  content: string;
}

export interface SkillCatalogEntryOut {
  id: number;
  workspace_id: number;
  is_global: boolean;
  name: string;
  description: string;
  manifest: string;
  files: SkillFileOut[];
  enabled: boolean;
  token_hint: string;
  version: string;
  revision: number;
  updated_at: string | null;
  updated_by: string | null;
  catalog_url_masked: string;
}

/** Writable fields. GET-only metadata is accepted and ignored on PUT. */
export interface SkillCatalogEntryIn {
  workspace_id: number;
  is_global: boolean;
  name: string;
  description: string;
  manifest: string;
  files: SkillFileIn[];
  enabled: boolean;
}

export interface SkillCatalogOut {
  workspace_id: number | null;
  entry_id: number;
  token_hint: string;
  catalog_url_masked: string;
  skill_count: number;
  enabled_skill_count: number;
}

export interface SkillCatalogListOut {
  revision: number;
  entries: SkillCatalogEntryOut[];
  catalogs: SkillCatalogOut[];
}

/**
 * Create/rotate responses include the full token and URL; updates deliberately
 * do not, so they may be null.
 */
export interface SkillCatalogMutationOut {
  id: number;
  name: string;
  version: string;
  revision: number;
  workspace_id: number;
  is_global: boolean;
  catalog_token: string | null;
  catalog_url: string | null;
}

export interface SkillCatalogReloadOut {
  revision: number;
}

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
  return `?expected_revision=${expectedRevision}`;
}

export async function listSkillCatalog(): Promise<SkillCatalogListOut> {
  return apiFetch("/api/admin/skills");
}

export async function getSkillCatalogEntry(id: number): Promise<SkillCatalogEntryOut> {
  return apiFetch(`/api/admin/skills/${id}`);
}

export async function createSkillCatalogEntry(
  body: SkillCatalogEntryIn,
  expectedRevision: number,
): Promise<SkillCatalogMutationOut> {
  return apiFetch(`/api/admin/skills${revisionQuery(expectedRevision)}`, {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export async function updateSkillCatalogEntry(
  id: number,
  body: SkillCatalogEntryIn,
  expectedRevision: number,
): Promise<SkillCatalogMutationOut> {
  return apiFetch(`/api/admin/skills/${id}${revisionQuery(expectedRevision)}`, {
    method: "PUT",
    body: JSON.stringify(body),
  });
}

export async function deleteSkillCatalogEntry(id: number, expectedRevision: number): Promise<void> {
  return apiFetch(`/api/admin/skills/${id}${revisionQuery(expectedRevision)}`, {
    method: "DELETE",
  });
}

export async function rotateSkillCatalogToken(
  id: number,
  expectedRevision: number,
): Promise<SkillCatalogMutationOut> {
  return apiFetch(`/api/admin/skills/${id}/rotate-token${revisionQuery(expectedRevision)}`, {
    method: "POST",
  });
}

export async function reloadSkillCatalog(): Promise<SkillCatalogReloadOut> {
  return apiFetch("/api/admin/skills/reload", { method: "POST" });
}

export function useSkillCatalog() {
  return useQuery({
    queryKey: QUERY_KEYS.skillCatalog,
    queryFn: listSkillCatalog,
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
