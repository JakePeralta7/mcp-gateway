/**
 * Raw Markdown for the in-app docs.
 *
 * The pages stay in the repository's `docs/content/` directory as plain
 * Markdown; Vite inlines them into the docs chunk at build time. Pages may be
 * nested one level (`section/page.md`), and `section/index.md` is the section
 * landing page at `/docs/section`.
 */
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

const PAGES: Record<string, string> = Object.fromEntries(
  Object.entries(modules).map(([path, markdown]) => [slugOf(path), markdown]),
);

/** Every page slug, sorted. Used to keep the navigation honest in development. */
export const DOCS_SLUGS = Object.keys(PAGES).sort();

export function getDocsMarkdown(slug: string): string | undefined {
  return PAGES[slug];
}
