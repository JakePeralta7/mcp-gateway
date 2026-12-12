import { useEffect, useRef, useState } from "react";
import { getDocsMarkdown, getDocsPage } from "../../docs/content";
import { DocsMarkdown } from "../../docs/markdown";

interface TocHeading {
  id: string;
  text: string;
  level: 2 | 3;
}

/** Render one docs page plus a table of contents derived from its headings. */
export function DocsArticle({ slug }: { slug: string }) {
  const markdown = getDocsMarkdown(slug);
  const containerRef = useRef<HTMLDivElement>(null);
  const [headings, setHeadings] = useState<TocHeading[]>([]);

  useEffect(() => {
    const page = getDocsPage(slug);
    document.title = page ? `${page.title} · mcp-gateway` : "Docs · mcp-gateway";
  }, [slug]);

  useEffect(() => {
    const root = containerRef.current;
    if (!root) return;
    const nodes = Array.from(root.querySelectorAll<HTMLHeadingElement>("h2[id], h3[id]"));
    setHeadings(
      nodes.map((node) => ({
        id: node.id,
        text: node.textContent ?? "",
        level: node.tagName === "H2" ? 2 : 3,
      })),
    );
  }, [markdown]);

  if (markdown === undefined) {
    return (
      <div className="py-12 text-center">
        <h1 className="text-lg font-semibold text-fg">Page not found</h1>
        <p className="mt-1 text-sm text-fg-muted">That documentation page does not exist.</p>
      </div>
    );
  }

  return (
    <div className="flex gap-10">
      <div ref={containerRef} className="min-w-0 flex-1">
        <DocsMarkdown markdown={markdown} baseSlug={slug} />
      </div>

      {headings.length > 0 ? (
        <aside className="hidden w-44 shrink-0 xl:block">
          <div className="sticky top-0">
            <p className="mb-2 text-xs font-semibold uppercase tracking-wide text-fg-faint">
              On this page
            </p>
            <ul className="border-l border-border-default">
              {headings.map((heading) => (
                <li key={heading.id}>
                  <a
                    href={`#${heading.id}`}
                    className={`block border-l-2 border-transparent py-0.5 pl-3 text-sm text-fg-muted hover:border-accent-600 hover:text-fg ${
                      heading.level === 3 ? "pl-6" : ""
                    }`}
                  >
                    {heading.text}
                  </a>
                </li>
              ))}
            </ul>
          </div>
        </aside>
      ) : null}
    </div>
  );
}
