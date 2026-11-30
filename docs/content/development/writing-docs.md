---
title: "Writing docs"
section: "Development"
order: 27
---

# Writing docs

These pages live in `docs/content/` as plain Markdown and are bundled into the
web app, which renders them at `/docs` inside the admin UI (and in a public
shell for anonymous visitors). There is no separate docs build or container.

## Workflow

```bash
cd web
pnpm dev          # docs live at http://127.0.0.1:5173/docs
pnpm typecheck
pnpm check:docs   # frontmatter, slugs, and generated nav
pnpm build        # inlines the Markdown into web/dist
```

Rebuild the frontend (or `docker compose up -d --build app`) after any docs
change.

## Structure

Pages can be nested one level:

```
docs/content/
├── index.md                    # /docs
├── getting-started/
│   ├── quickstart.md           # /docs/getting-started/quickstart
│   └── connect-agent.md        # /docs/getting-started/connect-agent
├── architecture/
│   ├── index.md                # /docs/architecture
│   ├── connections.md          # /docs/architecture/connections
│   └── tool-exposure.md        # /docs/architecture/tool-exposure
...
```

- `section/index.md` → section landing page at `/docs/section`
- `section/page.md` → `/docs/section/page`

## Navigation

Each Markdown file owns its sidebar metadata in frontmatter; there is no
hand-maintained nav list:

```markdown
---
title: "Page title"
section: "Section name"
order: 12
---

# Page title
```

- `title` is the sidebar/search title; `section` groups pages in the sidebar
  (empty only for the overview page).
- `order` is a unique integer across all pages and controls sidebar order.
- `pnpm check:docs` fails on missing fields, duplicate slugs, duplicate
  orders, and drift between the glob and the generated nav.

The browser derives `DOCS_NAV`, section grouping, and the search index from the
same frontmatter and strips the block before rendering.

## Linking

Use relative `.md` paths between pages:

```markdown
[Architecture overview](../architecture/index.md)
[Connections](../architecture/connections.md)
[Tool exposure](../architecture/tool-exposure.md)
[Quick start](../getting-started/quickstart.md)
```

The renderer maps these to router links. External links open in a new tab.

## Markdown features

Supported (GitHub-flavoured):
- Tables, task lists, fenced code with syntax highlighting
- Headings H1–H3 (H2/H3 appear in the "On this page" TOC)
- Autolinked headings

Not supported (MkDocs-only):
- Admonitions (`!!! note`)
- Tabs (`=== "Tab 1"`)
- Includes

## Style guide

| Rule | Why |
|------|-----|
| One H1 per page (`# Title`) | Accessibility, SEO |
| Use H2 for main sections, H3 for details | TOC only reads H2/H3 |
| One topic per page | Keeps pages scannable |
| Cross-link instead of duplicating | Single source of truth |
| Use tables for reference, numbered steps for how-to | Scannability |
| Placeholders only: `<catalog env>`, `<data volume token>` | No real secrets in public bundle |

## Diátaxis alignment

We loosely follow the [Diátaxis](https://diataxis.fr) framework:

| Type | Purpose | Example pages |
|------|---------|---------------|
| Tutorial | Learning-oriented | `getting-started/quickstart.md` |
| How-to | Goal-oriented | `operations/troubleshooting.md`, `mcp-catalog/lifecycle.md` |
| Reference | Information-oriented | `operations/configuration.md`, `api.md`, `mcp-catalog/index.md` |
| Explanation | Understanding-oriented | `architecture/index.md`, `security/index.md` |

Keep each page predominantly one type. Don't mix tutorials with reference tables.

## See also

- [Development overview](index.md)
- [Architecture → Tool exposure](../architecture/tool-exposure.md) — for tool cache docs