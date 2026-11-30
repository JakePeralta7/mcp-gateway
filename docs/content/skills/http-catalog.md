---
title: "HTTP catalogs"
section: "Skills"
order: 21
---

# HTTP catalogs

An HTTP skill catalog is a public-but-unguessable URL served by the gateway. It
follows the common `SKILL.md` skill format: a client fetches `index.json`, then
downloads the listed files with plain `GET` requests. OpenCode V2 is a supported
client; setup steps are below.

A catalog covers a whole scope: global (every `is_global=true` skill, regardless
of owner), or one workspace's non-global skills plus those global skills.
Configure the URL once. New skills and content edits appear without another
client config change; owner workspace and Global visibility are fixed after
creation.

## Set up OpenCode

1. Open **Skills** in the admin UI. Create a skill (blank or imported) and copy
   the full catalog URL from the setup dialog, which opens after every create.
   For a catalog you already configured, open **Setup instructions** on the
   card; its token stays masked until you rotate it.
2. Open your `opencode.json` file. Use the project file at
   `.opencode/opencode.json` or `.opencode/opencode.jsonc`, or the global file at
   `~/.config/opencode/opencode.json` / `opencode.jsonc`.
3. Add the catalog URL to the `skills` array once. Keep the trailing slash.
   OpenCode combines `skills` arrays from every config file it discovers:

   ```json
   {
     "skills": [
       "https://gateway.example.com/.well-known/skills/<opaque token>/"
     ]
   }
   ```

4. Restart or reload OpenCode. The next discovery fetches `index.json`, which
   lists every enabled skill in that catalog. Later edits are picked up from
   each skill's version without a new URL. Owner workspace and Global visibility
   are fixed after creation; delete and recreate a skill to move it.
5. Treat the URL as a credential and use HTTPS. Rotate the catalog token if it
   is exposed, then update that one config entry.

Never paste a real token into tickets, chat, docs, or source control.

## URL shape

The admin API returns a catalog URL like this (placeholder token shown):

```text
https://gateway.example.com/.well-known/skills/<opaque token>/
```

The trailing slash is part of the URL. Keep it exactly as shown: clients treat
the catalog URL as a base and append `index.json`, `<skill name>/SKILL.md`, and
other relative file paths. Adding a second slash or removing the final one
breaks resolution.

## No auth headers

Clients send no `Authorization` header and no gateway session cookie to a
catalog URL. The opaque path token is the bearer credential: anyone who reads
the URL can read the catalog. Use HTTPS, restrict who can see the config, and
rotate the token if it is exposed. A disabled, deleted, or rotated-away catalog
returns `404`.

Audit rows do not contain the token; they use the catalog's numeric ID, skill
name, and (for file reads) the file path. Ordinary HTTP access logs can still
include the requested URL path, so protect or redact those logs and rotate the
token if either is exposed.

## `index.json`

A `GET` of `<catalog_url>index.json` returns every enabled skill in the catalog:

```json
{
  "skills": [
    {
      "name": "code-review",
      "version": "0123456789abcdef",
      "files": [
        "SKILL.md",
        "references/checklist.md"
      ]
    },
    {
      "name": "release-notes",
      "version": "fedcba9876543210",
      "files": [
        "SKILL.md"
      ]
    }
  ]
}
```

Each `files` entry is resolved relative to the catalog URL, so the first
skill's second file is fetched from
`<catalog_url>code-review/references/checklist.md`. `SKILL.md` is always
included. Files are sorted by path.

A workspace catalog includes global skills owned by any workspace, but the
index is sorted by skill name. Names are unique within the catalog.

## Version-based cache

Each skill's `version` is the first 16 hex characters of a SHA-256 hash over the
sorted list of file paths, `sha256:<digest>` values, and byte sizes. It changes
whenever that skill's manifest or file content changes, and stays the same for
edits that do not change served content (such as toggling `enabled`). Catalog
responses set `Cache-Control: no-store`, so clients revalidate instead of
relying on HTTP caching; the version tells them whether their locally cached
copy needs updating.

## `SKILL.md` rules

`SKILL.md` is the manifest and must start with YAML frontmatter:

```markdown
---
name: code-review
description: Review a change for correctness and style
---

# Code review

Skill instructions go here.
```

- The first line is `---`, followed by a YAML mapping, then a closing `---` line.
- `name` and `description` must be non-empty strings and must exactly match the
  values in **Skills** → Edit.
- `name` is 1–64 lowercase letters, digits, and single hyphens (kebab-case).
- `description` is 1–1024 characters and cannot be blank.
- The Markdown body after the frontmatter is the actual skill instruction text.
- Do not add `SKILL.md` again as an additional file; it is served as the
  manifest.

## Additional files

Additional files are useful for long reference material that should not bloat
the manifest. Paths are relative, use `/` separators, and may contain only
letters, digits, dots, hyphens, and underscores. Each segment may start with a
letter, digit, or underscore, so files like `rules/_template.md` are valid.
Segments starting with `.`, plus `.` and `..`, are rejected. A skill may contain
at most 512 files including `SKILL.md`, up to 16 MiB total content, and each
path is limited to 500 characters. Only UTF-8 text is supported; binary assets
cannot be stored as skill files.

The easiest way to publish an existing skill is **New skill → Import skill…**:
drop a `.zip`, or use the folder picker, then review the name, description,
owner workspace, **Global** flag, file tree and per-file preview before importing. A ZIP may contain
`SKILL.md` at its root or a single wrapping directory (for example
`ui-design/SKILL.md`); the wrapper is stripped. Hidden files, `.DS_Store` and
`__MACOSX` entries are skipped with a warning. Name and description edits in the
review step are applied to the manifest frontmatter. Use **Download ZIP** on a
skill row to export the same structure again.

Import validation happens in the browser and the regular admin API enforces the
same rules on save; server-side validation failures are returned as `400` with a
readable `detail` message shown in the dialog's error area.
