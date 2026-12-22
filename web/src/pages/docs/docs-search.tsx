import { useNavigate } from "@tanstack/react-router";
import { cn } from "@ui/lib/cn";
import { Input } from "@ui/ui/FormField";
import { Search } from "lucide-react";
import { type KeyboardEvent, useId, useMemo, useState } from "react";
import { searchDocs } from "../../docs/search";

/**
 * Docs search combobox: the input owns the listbox interaction
 * (aria-activedescendant + arrow keys), while each result stays a real link
 * for pointer and screen-reader users. Enter opens the active result.
 */
export function DocsSearch({ className }: { className?: string }) {
  const navigate = useNavigate();
  const [query, setQuery] = useState("");
  const [activeIndex, setActiveIndex] = useState(0);
  const listboxId = useId();
  const results = useMemo(() => searchDocs(query), [query]);
  const trimmed = query.trim();
  const expanded = trimmed.length > 0;
  const showListbox = expanded && results.length > 0;
  const safeIndex = results.length > 0 ? Math.min(activeIndex, results.length - 1) : -1;
  const optionId = (index: number) => `${listboxId}-option-${index}`;
  const activeOptionId = safeIndex >= 0 ? optionId(safeIndex) : undefined;

  const openResult = (index: number) => {
    const result = results[index];
    if (!result) return;
    if (result.slug) {
      void navigate({ to: "/docs/$", params: { _splat: result.slug } });
    } else {
      void navigate({ to: "/docs" });
    }
    setQuery("");
    setActiveIndex(0);
  };

  const handleKeyDown = (event: KeyboardEvent<HTMLInputElement>) => {
    if (event.key === "Escape") {
      if (query) {
        event.preventDefault();
        setQuery("");
        setActiveIndex(0);
      }
      return;
    }
    if (!expanded || results.length === 0) return;
    const last = results.length - 1;
    switch (event.key) {
      case "ArrowDown":
        event.preventDefault();
        setActiveIndex((safeIndex + 1) % results.length);
        break;
      case "ArrowUp":
        event.preventDefault();
        setActiveIndex((safeIndex - 1 + results.length) % results.length);
        break;
      case "Home":
        event.preventDefault();
        setActiveIndex(0);
        break;
      case "End":
        event.preventDefault();
        setActiveIndex(last);
        break;
      case "Enter":
        event.preventDefault();
        openResult(safeIndex);
        break;
      default:
        break;
    }
  };

  return (
    <div className={cn("space-y-2", className)}>
      <div className="relative">
        <Search
          aria-hidden
          className="pointer-events-none absolute left-2.5 top-1/2 h-4 w-4 -translate-y-1/2 text-fg-subtle"
        />
        <Input
          type="search"
          role="combobox"
          value={query}
          onChange={(event) => {
            setQuery(event.target.value);
            setActiveIndex(0);
          }}
          onKeyDown={handleKeyDown}
          placeholder="Search docs"
          aria-label="Search documentation"
          aria-expanded={showListbox}
          aria-controls={showListbox ? listboxId : undefined}
          aria-autocomplete="list"
          aria-activedescendant={showListbox ? activeOptionId : undefined}
          autoComplete="off"
          className="h-9 pl-8"
        />
      </div>

      <div role="status" aria-live="polite" className="sr-only">
        {expanded ? `${results.length} ${results.length === 1 ? "result" : "results"}` : ""}
      </div>

      {expanded && results.length === 0 ? (
        <p className="px-2 py-1 text-sm text-fg-faint">No matches</p>
      ) : null}

      {showListbox ? (
        <div
          id={listboxId}
          role="listbox"
          aria-label="Documentation search results"
          className="space-y-1"
        >
          {results.map((result, index) => (
            // biome-ignore lint/a11y/useKeyWithClickEvents: the combobox input owns keyboard interaction (arrows move, Enter opens the active option).
            <div
              key={result.slug || "index"}
              id={optionId(index)}
              role="option"
              tabIndex={-1}
              aria-selected={index === safeIndex}
              onMouseEnter={() => setActiveIndex(index)}
              onClick={() => openResult(index)}
              className={cn(
                "cursor-pointer rounded-md px-2 py-1.5 hover:bg-bg-muted",
                index === safeIndex && "bg-bg-muted",
              )}
            >
              <span className="block text-sm font-medium text-fg">{result.title}</span>
              <span className="block truncate text-xs text-fg-faint">{result.snippet}</span>
            </div>
          ))}
        </div>
      ) : null}
    </div>
  );
}
