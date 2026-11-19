import { Search } from "lucide-react";
import { useMemo, useState } from "react";
import { cn } from "../../lib/utils";
import { DocsLink } from "../../docs/link";
import { searchDocs } from "../../docs/search";

export function DocsSearch({ className }: { className?: string }) {
  const [query, setQuery] = useState("");
  const results = useMemo(() => searchDocs(query), [query]);
  const trimmed = query.trim();

  return (
    <div className={cn("space-y-2", className)}>
      <div className="relative">
        <Search className="pointer-events-none absolute left-2.5 top-1/2 h-4 w-4 -translate-y-1/2 text-fg-subtle" />
        <input
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          placeholder="Search docs"
          aria-label="Search documentation"
          className="focus-ring h-9 w-full rounded-md border border-border-default bg-bg-surface pl-8 pr-2 text-sm text-fg placeholder:text-fg-subtle"
        />
      </div>

      {trimmed ? (
        <ul className="space-y-1">
          {results.length === 0 ? (
            <li className="px-2 py-1 text-sm text-fg-subtle">No matches</li>
          ) : (
            results.map((result) => (
              <li key={result.slug || "index"}>
                <DocsLink
                  slug={result.slug}
                  onClick={() => setQuery("")}
                  className="block rounded-md px-2 py-1.5 hover:bg-bg-muted"
                >
                  <span className="block text-sm font-medium text-fg">{result.title}</span>
                  <span className="block truncate text-xs text-fg-subtle">{result.snippet}</span>
                </DocsLink>
              </li>
            ))
          )}
        </ul>
      ) : null}
    </div>
  );
}
