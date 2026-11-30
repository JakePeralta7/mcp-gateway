---
title: "Operations"
section: "Skills"
order: 22
---

# Skills operations

Skill writes are admin-only and use the session cookie. They are stored in
Postgres, with a singleton revision for optimistic concurrency and a Postgres
`NOTIFY` on `mcp_gateway_skill_catalog` so other replicas reload their in-memory
snapshot.

## Catalogs and scopes

A catalog token belongs to a scope, not a single skill:

| Scope | Serves |
| --- | --- |
| Global (`is_global=true`) | Every enabled global skill, regardless of owner workspace |
| Workspace | Every enabled global skill plus that workspace's non-global skills |

Every skill has a required owner workspace for RBAC. `is_global` is an
independent visibility flag; a global skill is served by the global catalog and
every workspace catalog, while a non-global skill is served only by its owner
workspace. Deleting a workspace cascades to the skills it owns.

All skills in a scope share one `catalog_token`. Adding a skill to an existing
scope reuses it, so clients need no config change. Names must be unique within
every catalog that can serve them: a workspace skill cannot collide with a
global skill, while two workspaces can use the same non-global name.

The last non-deleted skill in a scope owns the catalog token. Deleting it
removes the catalog; deleting any other skill leaves the URL working. Changing a
skill's owner workspace or `is_global` flag moves it to the token for the new
scope.

## Admin UI

All actions live under **Skills** in the admin UI. The header workspace selector
scopes the page to one workspace while still showing all global skills. The table
shows the owner workspace for every skill and a **Global** column with `True` or
`False`:

| Action | What it does |
| --- | --- |
| New skill → Blank skill | Adds a skill from the form and shows the catalog URL |
| New skill → Import skill… | Reviews a ZIP or folder, adds all its files, and shows the catalog URL |
| Download ZIP | Exports one skill, including nested files, as a portable ZIP bundle |
| Edit | Changes identity, enabled state, `SKILL.md`, and files; owner and **Global** are fixed |
| Enable/disable | Edit the entry and toggle **Enabled**; disabled skills are omitted from `index.json` |
| Move a skill | Delete and recreate it with the target owner workspace and **Global** flag |
| Setup instructions | Shows OpenCode steps and the masked URL for one catalog card; create/import and rotation reveal the full URL |
| Rotate token | Issues a new token for the whole catalog and shows it once |
| Delete | Tombstones one skill; the catalog remains if other skills exist |
| Reload | Refreshes the in-memory catalog on the replica that handles the request |

List views show `catalog_url_masked`: the token is replaced with `************`
plus its last four characters. Full tokens are returned by create/import and
catalog token rotation; there is no later "reveal" endpoint. The UI opens the
setup dialog on every create/import so the URL can be copied immediately.

## API

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/admin/skills` | List entries, catalog summaries, and global `revision` |
| `POST` | `/api/admin/skills?expected_revision=<n>` | Create; reveals the catalog token/URL |
| `GET` | `/api/admin/skills/{id}` | Read one entry (masked URL) |
| `PUT` | `/api/admin/skills/{id}?expected_revision=<n>` | Update; rejects scope changes and does not reveal the token |
| `DELETE` | `/api/admin/skills/{id}?expected_revision=<n>` | Delete one skill (204) |
| `POST` | `/api/admin/skills/{id}/rotate-token?expected_revision=<n>` | Rotate the whole catalog; reveals the new token/URL |
| `POST` | `/api/admin/skills/reload` | Reload the handling replica; returns `{"revision": <n>}` |

A `GET` response can be sent back to `PUT` verbatim: GET-only metadata such as
`id`, `version`, `revision`, `updated_at`, `updated_by`, and
`catalog_url_masked` is accepted and ignored. `workspace_id` and `is_global`
must match the stored values; changing either is rejected with `400`. The
`catalogs` array in the list response is informational and cannot be written
back.

ZIP import and export are browser-only conveniences: the UI parses or builds the
archive and sends or reads the same JSON fields above. There is no separate
upload endpoint and no file volume for skill content.

## Revisions and conflicts

Every create, update, delete, and rotate increments the singleton catalog
revision. Send the value most recently read from `GET /api/admin/skills` as
`expected_revision`. If another admin or replica changed the catalog first, the
API returns `409` with a detail like `expected 3, current 4`. The UI refetches,
discards the stale draft, and shows a conflict notice so you can reopen the
entry with current values. Manual reload does not bump the revision or notify
other replicas; ordinary writes do.

The per-entry `revision` in a `GET` response records the catalog revision when
that row was last written. It is not a separate skill counter; use `version`
for content changes.

## Audit events

Audit rows are written to ClickHouse with catalog and skill IDs. The opaque
token is never stored in audit details.

| Operation | Dataset | Action | When it is written |
| --- | --- | --- | --- |
| `skill_catalog_created` | `skill_catalog_change` | `create` | A skill is created (name, version, owner workspace, global flag) |
| `skill_catalog_updated` | `skill_catalog_change` | `update` | Content, enabled state, or catalog assignment changes |
| `skill_catalog_deleted` | `skill_catalog_change` | `delete` | A skill is tombstoned |
| `skill_catalog_token_rotated` | `skill_catalog_change` | `rotate_token` | A catalog's token is replaced for every skill in scope |
| `skill_catalog_reloaded` | `skill_catalog_change` | `reload` | Manual reload is requested |
| `skill_catalog_index_served` | `skill_catalog_activity` | `serve_index` | A client fetches `index.json` (catalog ID and skill count) |
| `skill_catalog_file_served` | `skill_catalog_activity` | `serve_file` | A client fetches a skill file (file path included) |

All seven operations are registered in `DATASETS`
(`src/mcp_gateway/audit/schema.py`), so none land in the `unknown` dataset.
Read events use `actor_type=skill_catalog`. Catalog read events inherit the
catalog's workspace; file events inherit the served skill's workspace. Admin
mutations use the admin session actor and inherit the skill's workspace (reload
is global and has none). The audit viewer presents each event as a sentence.
Use it to filter on `operation`, `dataset`, `action`, or the `skill_catalog_id`
detail.

## Troubleshooting

| Symptom | Likely cause |
| --- | --- |
| `404` from a catalog URL | Token rotated, catalog removed, or client uses a deleted/rotated URL |
| New skill not listed | Skill is disabled, in a different scope, or the client has not refetched `index.json` |
| `400` on save | Frontmatter mismatch, duplicate name in scope, invalid path, too many/too large files |
| Import stops with a warning | Hidden/binary entries were skipped, or the ZIP had no `SKILL.md`; fix the bundle and import again |
| `409` on save or delete | Another write changed the revision; reload and retry |
| `403` from an admin endpoint | Session is missing or the user is not a superadmin |
| Client does not see an edit | Config uses a stale/rotated URL or a missing trailing slash; copy the current catalog URL again |

The database is the source of truth, so include `skill_catalog_state`,
`skill_catalog_entries`, and `skill_catalog_files` in backups. No separate file
volume is used for hosted skill content.
