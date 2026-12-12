/**
 * Raw Markdown for the in-app docs.
 *
 * The pages stay in the repository's `docs/content/` directory as plain
 * Markdown; Vite inlines them into the docs chunk at build time. Pages may be
 * nested one level (`section/page.md`), and `section/index.md` is the section
 * landing page at `/docs/section`. Frontmatter owns the title, section, and
 * order; the body is stripped before rendering and search indexing.
 */
import { type DocsFrontmatter, parseDocsFrontmatter } from "./frontmatter";

const modules = import.meta.glob("../../../docs/content/**/*.md", {
  eager: true,
  query: "?raw",
  import: "default",
}) as Record<string, string>;

const CONTENT_MARKER = "/docs/content/";

function slugOf(path: string): string {
  const marker = path.lastIndexOf(CONTENT_MARKER);
  const relative = (marker === -1 ? path : path.slice(marker + CONTENT_MARKER.length)).replace(
    /\.md$/,
    "",
  );
  if (relative === "index") return "";
  return relative.endsWith("/index") ? relative.slice(0, -"/index".length) : relative;
}

export interface DocsPage extends DocsFrontmatter {
  slug: string;
  markdown: string;
}

const pages: DocsPage[] = Object.entries(modules).map(([path, raw]) => {
  const { meta, body } = parseDocsFrontmatter(raw, path);
  return { slug: slugOf(path), ...meta, markdown: body };
});

const seen = new Set<string>();
for (const page of pages) {
  if (seen.has(page.slug)) throw new Error(`Duplicate docs slug: ${page.slug}`);
  seen.add(page.slug);
}

/** Every docs page, ordered by the frontmatter `order` field. */
export const DOCS_PAGES: DocsPage[] = [...pages].sort((a, b) => a.order - b.order);

export const DOCS_SLUGS = pages.map((page) => page.slug).sort();

export function getDocsPage(slug: string): DocsPage | undefined {
  return pages.find((page) => page.slug === slug);
}

export function getDocsMarkdown(slug: string): string | undefined {
  return getDocsPage(slug)?.markdown;
}
