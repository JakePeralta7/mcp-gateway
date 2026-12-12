import { useMemo } from "react";
import Markdown, { type Components } from "react-markdown";
import rehypeAutolinkHeadings from "rehype-autolink-headings";
import rehypeHighlight from "rehype-highlight";
import rehypeSlug from "rehype-slug";
import remarkGfm from "remark-gfm";
import { useInstanceUrl } from "./context";

import "../styles/highlight.css";
import { DocsLink } from "./link";

export function resolveHref(href: string, baseSlug: string): string {
  if (href.startsWith("http://") || href.startsWith("https://")) {
    return href;
  }
  if (href.startsWith("#")) {
    return href;
  }
  if (href.endsWith(".md")) {
    const path = href.replace(/\.md$/, "");
    // Absolute (site-root) links bypass the current directory.
    const absolute = path.startsWith("/");
    const baseDir = absolute || !baseSlug ? "" : baseSlug.replace(/[^/]*$/, "");
    const segments: string[] = [];
    for (const segment of `${baseDir}${path.replace(/^\//, "")}`.split("/")) {
      if (!segment || segment === ".") continue;
      if (segment === "..") segments.pop();
      else segments.push(segment);
    }
    let slug = segments.join("/");
    if (slug === "index") slug = "";
    // `section/index.md` is the landing page at `/docs/section`.
    if (slug.endsWith("/index")) slug = slug.slice(0, -"/index".length);
    return `/docs/${slug}`;
  }
  return href;
}

/** Replace hardcoded localhost URLs in markdown with the actual instance URL. */
function replaceInstanceUrls(markdown: string, instanceUrl: string): string {
  if (!instanceUrl) return markdown;
  return markdown
    .replace(/http:\/\/localhost:8001/g, instanceUrl)
    .replace(/http:\/\/127\.0\.0\.1:8000/g, instanceUrl)
    .replace(/http:\/\/localhost:5173/g, instanceUrl);
}

/**
 * Build the react-markdown component map for one page. The factory closes
 * over `baseSlug` so relative `.md` links resolve against the page that
 * rendered them — no shared mutable global, so concurrent renders of two
 * pages cannot cross-contaminate each other's links.
 */
export function componentsFor(baseSlug: string): Components {
  return {
    a({ href = "", children, ...props }) {
      const resolvedHref = resolveHref(href, baseSlug);

      if (resolvedHref.startsWith("http://") || resolvedHref.startsWith("https://")) {
        return (
          <a href={resolvedHref} target="_blank" rel="noreferrer" {...props}>
            {children}
          </a>
        );
      }
      if (resolvedHref.startsWith("#")) {
        return (
          <a href={resolvedHref} {...props}>
            {children}
          </a>
        );
      }
      // Internal docs link - filter out anchor onClick which has wrong signature for DocsLink
      const { onClick, ...restProps } = props;
      const slug = resolvedHref.replace(/^\/docs\//, "").replace(/\/$/, "");
      return (
        <DocsLink slug={slug === "index" ? "" : slug} {...restProps}>
          {children}
        </DocsLink>
      );
    },
  };
}

/** Render one docs page with GitHub-flavoured Markdown and app styling. */
export function DocsMarkdown({ markdown, baseSlug = "" }: { markdown: string; baseSlug?: string }) {
  const instanceUrl = useInstanceUrl();
  const processedMarkdown = replaceInstanceUrls(markdown, instanceUrl);
  const components = useMemo(() => componentsFor(baseSlug), [baseSlug]);

  return (
    <div className="prose prose-sm max-w-prose prose-headings:scroll-mt-20">
      <Markdown
        remarkPlugins={[remarkGfm]}
        rehypePlugins={[
          rehypeSlug,
          [rehypeAutolinkHeadings, { behavior: "wrap" }],
          rehypeHighlight,
        ]}
        components={components}
      >
        {processedMarkdown}
      </Markdown>
    </div>
  );
}
