import { useLocation } from "@tanstack/react-router";
import { DocsArticle } from "./docs-article";
import { DocsNav } from "./docs-nav";
import { DocsSearch } from "./docs-search";

function DocsPage({ slug }: { slug: string }) {
  return (
    <div className="mx-auto w-full max-w-6xl px-4 sm:px-6">
      <div className="mb-6 lg:hidden">
        <DocsSearch className="mb-3" />
        <DocsNav horizontal />
      </div>

      <div className="flex gap-8">
        <aside className="hidden w-56 shrink-0 lg:block">
          <div className="sticky top-0 space-y-4">
            <DocsSearch />
            <DocsNav />
          </div>
        </aside>

        <div className="min-w-0 flex-1">
          <DocsArticle slug={slug} />
        </div>
      </div>
    </div>
  );
}

/** Route component: resolves the page slug from the URL. */
export function DocsPageRoute() {
  const { pathname } = useLocation();
  const slug =
    pathname === "/docs" || pathname === "/docs/"
      ? ""
      : pathname.replace(/^\/docs\//, "").replace(/\/$/, "");
  return <DocsPage slug={slug} />;
}
