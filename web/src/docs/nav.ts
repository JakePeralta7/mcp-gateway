import { DOCS_PAGES } from "./content";

export interface DocsNavItem {
  /** URL slug under /docs; an empty string is the overview page. */
  slug: string;
  title: string;
  /** Sidebar group; empty for the top-level overview link. */
  section: string;
  order: number;
}

export interface DocsNavSection {
  title: string;
  items: DocsNavItem[];
}

/**
 * Generated from the Markdown frontmatter in `docs/content`. Do not
 * hand-maintain this list: add or reorder a page by editing its frontmatter.
 */
export const DOCS_NAV: DocsNavItem[] = DOCS_PAGES.map((page) => ({
  slug: page.slug,
  title: page.title,
  section: page.section,
  order: page.order,
}));

/** Sections in sidebar order, with their pages in frontmatter order. */
export const DOCS_SECTIONS: DocsNavSection[] = (() => {
  const sections: DocsNavSection[] = [];
  const byTitle = new Map<string, DocsNavSection>();
  for (const item of DOCS_NAV) {
    if (!item.section) continue;
    let section = byTitle.get(item.section);
    if (!section) {
      section = { title: item.section, items: [] };
      byTitle.set(item.section, section);
      sections.push(section);
    }
    section.items.push(item);
  }
  return sections;
})();

/** The overview link rendered above the sections. */
export const DOCS_HOME = DOCS_NAV.find((item) => !item.section);

export const DOCS_TITLES = new Map(DOCS_NAV.map((item) => [item.slug, item.title]));
