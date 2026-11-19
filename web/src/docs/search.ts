import { getDocsMarkdown } from "./content";
import { DOCS_NAV } from "./nav";

export interface DocsSearchResult {
  slug: string;
  title: string;
  snippet: string;
}

interface IndexedPage {
  slug: string;
  title: string;
  body: string;
}

/** Strip Markdown syntax so search matches prose, not punctuation. */
function toPlainText(markdown: string): string {
  return markdown
    .replace(/```[\s\S]*?```/g, " ")
    .replace(/`([^`]+)`/g, "$1")
    .replace(/!\[[^\]]*\]\([^)]*\)/g, " ")
    .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
    .replace(/^#{1,6}\s+/gm, "")
    .replace(/[|*_>~]/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}

const PAGES: IndexedPage[] = DOCS_NAV.map(({ slug, title }) => ({
  slug,
  title,
  body: toPlainText(getDocsMarkdown(slug) ?? ""),
}));

function occurrences(haystack: string, needle: string): number {
  let count = 0;
  let index = haystack.indexOf(needle);
  while (index !== -1) {
    count += 1;
    index = haystack.indexOf(needle, index + needle.length);
  }
  return count;
}

function snippet(body: string, term: string): string {
  const index = body.toLowerCase().indexOf(term);
  if (index === -1) return body.slice(0, 140);
  const start = Math.max(0, index - 60);
  const end = Math.min(body.length, index + 80);
  const prefix = start > 0 ? "…" : "";
  const suffix = end < body.length ? "…" : "";
  return `${prefix}${body.slice(start, end).trim()}${suffix}`;
}

export function searchDocs(query: string, limit = 8): DocsSearchResult[] {
  const terms = query.toLowerCase().split(/\s+/).filter(Boolean);
  if (terms.length === 0) return [];

  const matches: Array<DocsSearchResult & { score: number }> = [];
  for (const page of PAGES) {
    const title = page.title.toLowerCase();
    const body = page.body.toLowerCase();
    let score = 0;
    for (const term of terms) {
      if (title.includes(term)) score += 5;
      score += Math.min(occurrences(body, term), 10);
    }
    if (score > 0) {
      matches.push({
        slug: page.slug,
        title: page.title,
        snippet: snippet(page.body, terms[0]),
        score,
      });
    }
  }

  matches.sort((a, b) => b.score - a.score);
  return matches
    .slice(0, limit)
    .map(({ slug, title, snippet: text }) => ({ slug, title, snippet: text }));
}
