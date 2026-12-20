---
title: "Git sources"
section: "Skills"
order: 31
---

# Git-backed skill sources

A skill source registers an HTTPS git repository (ref, optional subdirectory
and optional token) whose `SKILL.md` bundles are synced into the hosted
catalog on a schedule. OpenCode keeps using the same catalog URL: a synced
skill is served exactly like a hand-authored one.

## What a sync does

1. Resolve the configured ref to a commit (`track`) or use the pinned commit
   (`pin`).
2. Shallow-fetch that commit with dulwich into a temporary bare repository.
   The runtime image has no git binary and no working tree is ever checked
   out, so repository hooks and filters cannot run.
3. Walk the tree (bounded depth, byte, file and skill budgets) and discover
   every `SKILL.md`. Symlinks, submodules and Git LFS pointers are rejected.
4. Validate each bundle with the same validator as manual authoring.
5. Either stage a revision for review (`auto_apply=false`, the default) or
   atomically upsert/tombstone the source-owned catalog entries in one
   transaction. A failure leaves the previously served catalog untouched.

## Configuration

Settings → **Skills sync** owns the global limits:

- `skills_sync_allowed_hosts` - HTTPS hosts allowed as sources (exact host or
  `*.suffix`). Empty means no source can be registered or synced.
- `skills_sync_poll_seconds`, `skills_sync_default_interval`,
  `skills_sync_min_interval` (5 minutes by default).
- `skills_sync_max_repo_bytes`, `skills_sync_max_skills`,
  `skills_sync_fetch_timeout_seconds` (wall-clock budget per fetch).
- `skills_sync_revision_retention` (per-source history kept).
- `skills_sync_auto_apply_default`.

A source's own interval, auto-apply flag and token override those defaults.
`source_mode=pin` requires a 40-character commit SHA as the ref. Tokens are
envelope-encrypted at rest and only a masked hint is ever returned.

## Admin UI

Open **Skills → Git sources** (admin only). The list follows the header
workspace selector: global sources are always shown, and each workspace's
sources appear when that workspace is selected.

- **New git source** registers a repository. Pick the owner workspace and
  whether the source is Global, then enter an HTTPS repository URL, a ref and
  mode (track a branch/tag or pin a 40-character commit), an optional
  subdirectory, the sync interval, auto-apply and enabled flags, and an
  optional write-only access token.
- The table shows scope, last status, next sync, last error and the masked
  credential hint. The token itself is never displayed.
- Row actions are **Sync now**, **Revision history**, **Edit source**,
  **Rotate credential** and **Delete source**. Delete asks for confirmation
  and detaches synced skills instead of deleting them; revision history is
  removed with the source.
- **Revision history** lists every revision with its state (`staged`,
  `applied`, `failed` or `superseded`), commit, manifest summary, diff and
  sanitized error. Review a staged revision and choose **Apply staged
  revision**, or **Roll back to this revision** for an older applied one;
  both actions are confirmed in place. **Sync now** in the dialog fetches the
  current ref again.
- Review-first is the default: with auto-apply off, a sync only stages a
  revision until an admin applies it. A manual sync takes the per-source lock,
  so a concurrent sync returns `409`.

## API

All routes are admin-only under `/api/admin/skills/sources`:

- `GET`/`POST` - list and register sources.
- `GET`/`PUT`/`DELETE /{id}` - inspect, edit, delete. Deleting a source
  detaches its entries; it does not delete synced skills.
- `POST /{id}/sync` - fetch and stage/apply now (`apply` overrides the source
  flag).
- `GET /{id}/revisions` - immutable history (commit, manifest, diff, state).
- `POST /{id}/revisions/{revision_id}/apply` - re-fetch that commit and apply.
- `POST /{id}/rollback?revision_id=...` - apply an older revision and audit it.
- `POST /{id}/rotate-credential` - replace the token.

Catalog revision conflicts return `409`. Sync outcomes are reported as
`applied`, `staged`, `unchanged`, `failed` or `locked` (another replica holds
the per-source advisory lock).

## Security notes

Skills are instructions for an agent, not passive data. The gateway validates
structure and limits, never executes skill scripts, and distributes only text.
Downloads are byte-bounded in transit, redirects are re-checked against the
host allowlist, and every fetch has a wall-clock timeout.
Trust comes from the host allowlist, review before apply, pinning and the
agent's own permission model. The catalog URL token remains a bearer
capability: treat it as a secret and rotate it on exposure.
