import { useLocation } from "@tanstack/react-router";
import { cn } from "@ui/lib/cn";
import { ChevronRight } from "lucide-react";
import { useState } from "react";
import { DocsLink } from "../../docs/link";
import {
  DOCS_HOME,
  DOCS_NAV,
  DOCS_SECTIONS,
  type DocsNavItem,
  type DocsNavSection,
} from "../../docs/nav";

function useActiveSlug(): string {
  const { pathname } = useLocation();
  if (pathname === "/docs" || pathname === "/docs/") return "";
  return pathname.replace(/^\/docs\//, "").replace(/\/$/, "");
}

function NavLink({
  item,
  active,
  horizontal,
  onNavigate,
  indent = 0,
}: {
  item: DocsNavItem;
  active: boolean;
  horizontal: boolean;
  onNavigate?: () => void;
  indent?: number;
}) {
  return (
    <DocsLink
      slug={item.slug}
      onClick={onNavigate}
      className={cn(
        "block rounded-md px-2.5 py-1.5 text-sm transition-colors",
        horizontal && "shrink-0 whitespace-nowrap",
        indent > 0 && "pl-6",
        active
          ? "bg-accent-50 font-medium text-accent-700"
          : "text-fg-muted hover:bg-bg-muted hover:text-fg",
      )}
    >
      {item.title}
    </DocsLink>
  );
}

function SectionHeader({
  section,
  isOpen,
  onToggle,
}: {
  section: DocsNavSection;
  isOpen: boolean;
  onToggle: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onToggle}
      className={cn(
        "flex items-center gap-1.5 w-full px-2.5 py-1.5 text-sm font-medium text-fg-faint hover:text-fg transition-colors rounded-md",
        "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent-500",
      )}
      aria-expanded={isOpen}
    >
      <ChevronRight
        className={cn(
          "h-3.5 w-3.5 text-fg-subtle transition-transform duration-fast",
          isOpen && "rotate-90",
        )}
        aria-hidden="true"
      />
      <span className="truncate">{section.title}</span>
    </button>
  );
}

/** Page list for the docs, grouped by collapsible sections in the sidebar. */
export function DocsNav({
  className,
  horizontal = false,
  onNavigate,
}: {
  className?: string;
  horizontal?: boolean;
  onNavigate?: () => void;
}) {
  const activeSlug = useActiveSlug();
  const [openSections, setOpenSections] = useState<Set<string>>(
    new Set(
      // Open sections that contain the active page
      DOCS_SECTIONS.filter((s) => s.items.some((item) => item.slug === activeSlug)).map(
        (s) => s.title,
      ),
    ),
  );

  const toggleSection = (title: string) => {
    setOpenSections((prev) => {
      const next = new Set(prev);
      if (next.has(title)) next.delete(title);
      else next.add(title);
      return next;
    });
  };

  if (horizontal) {
    return (
      <nav aria-label="Documentation" className={cn("flex gap-1 overflow-x-auto pb-1", className)}>
        {DOCS_NAV.map((item) => (
          <NavLink
            key={item.slug || "index"}
            item={item}
            active={item.slug === activeSlug}
            horizontal
            onNavigate={onNavigate}
          />
        ))}
      </nav>
    );
  }

  return (
    <nav aria-label="Documentation" className={cn("space-y-2", className)}>
      {DOCS_HOME ? (
        <NavLink
          item={DOCS_HOME}
          active={DOCS_HOME.slug === activeSlug}
          horizontal={false}
          onNavigate={onNavigate}
        />
      ) : null}

      {DOCS_SECTIONS.map((section) => {
        const isOpen = openSections.has(section.title);
        return (
          <div key={section.title} className="space-y-1">
            <SectionHeader
              section={section}
              isOpen={isOpen}
              onToggle={() => toggleSection(section.title)}
            />
            {isOpen && (
              <div className="space-y-0.5 pl-2 border-l border-border-default/50">
                {section.items.map((item) => (
                  <NavLink
                    key={item.slug || "index"}
                    item={item}
                    active={item.slug === activeSlug}
                    horizontal={false}
                    onNavigate={onNavigate}
                    indent={1}
                  />
                ))}
              </div>
            )}
          </div>
        );
      })}
    </nav>
  );
}
