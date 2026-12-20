---
title: "Skills"
section: "Skills"
order: 20
---

# Skills

The gateway hosts skills as HTTP catalogs: one opaque path token identifies one
catalog, and the catalog serves an `index.json` plus every advertised `SKILL.md`
and supporting file. Clients such as OpenCode can load all skills in a catalog
from a single URL.

There is one catalog per scope:

- The **global catalog** serves every skill with `is_global=true`.
- Each **workspace catalog** serves every global skill plus the non-global skills
  owned by that workspace.

Every skill has an owner workspace for RBAC; `is_global` is a separate
visibility flag. A global skill can be owned by any workspace and is still
served by every catalog. This means a client is configured once per
workspace/project. Adding, editing, or disabling a skill later needs no client
config change. The workspace boundary is preserved for non-global skills: a
workspace token cannot read another workspace's non-global skills.

This is separate from MCP tools and agent API keys. An HTTP client makes plain
`GET` requests and sends no authorization headers. The opaque token in the path
is the credential, so treat the whole URL as a secret.

Entries live in Postgres and are managed from **Skills** (admin only) in the UI.
Use the header workspace selector to scope the page to one workspace; global
skills are included with every workspace regardless of their owner. Writes are
validated, audited, and published to other replicas over Postgres
`LISTEN/NOTIFY`; no app restart is required. Deleting a workspace cascades to
the skills it owns, including global ones.

## What a catalog contains

Each skill entry has:

- a skill name and description (kebab-case name, matching `SKILL.md` frontmatter)
- a `SKILL.md` manifest with YAML frontmatter and Markdown instructions
- zero or more additional files in nested directories (for example
  `references/example.md`)
- a required owner workspace and an `is_global` visibility flag
- an `enabled` flag
- a content-derived `version`

Names must be unique within every catalog that can serve them. A workspace skill
therefore cannot reuse a global skill's name, but two different workspaces may
use the same name.

The gateway computes a `version` from the file paths, digests, and sizes. When
you change skill content and save, the version changes so clients know to
refresh their cached copy. Public responses use `Cache-Control: no-store`.

## Admin workflow

1. Open **Skills** in the admin UI. Select a workspace in the header to see its
   non-global catalog plus the global catalog. The table's **Workspace** column
   shows each skill's owner, and **Global** shows `True` or `False`. The
   **Catalogs** section shows one masked URL per visible catalog.
2. Choose **New skill** → **Blank skill** to author one in the form, or
   **New skill** → **Import skill…** to upload a skill directory as a ZIP or
   pick a folder. The import dialog reviews `SKILL.md`, the full file tree, the
   owner workspace, and the **Global** flag before saving. Editable name and
   description changes are written back to the manifest frontmatter.
3. The setup dialog opens after every create or import with the full catalog
   URL; catalog token rotation shows the new full URL too. The card's **Setup
   instructions** button otherwise shows the masked URL.
4. Edit an entry later to change content or enable/disable it. The owner
   workspace and **Global** flag are fixed after creation, so moving a skill
   means deleting and recreating it. **Download ZIP** in the row actions exports
   a skill as a portable directory bundle. Content edits need no client config
   change.
5. Use **Rotate token** on a catalog card if its URL may have leaked. Every
   skill in that catalog moves to the new token at once. Use **Reload** to
   refresh the replica handling the request.
6. Open **Skills → Git sources** to register an HTTPS repository and sync its
   `SKILL.md` bundles on a schedule. Review staged revisions in the history
   dialog before applying them, and roll back there if needed. See
   [Git sources](source-sync.md).

Deleting the last skill in a scope removes its catalog. Deleting any other skill
leaves the catalog URL working for the remaining skills.

## Where to next

- [HTTP catalogs](http-catalog.md) — OpenCode setup, URL shape, `index.json`,
  frontmatter rules, and caching.
- [Operations](operations.md) — API, revisions, audit events, rotation, and
  troubleshooting.
- [Git sources](source-sync.md) — register a repository and sync its
  `SKILL.md` bundles on a schedule, with review, history and rollback.
