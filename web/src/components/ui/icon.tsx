import { cn } from "@ui/lib/cn";
import { type CSSProperties, useEffect, useMemo, useState } from "react";
import { useIsDark } from "../../contexts/theme";
import {
  type BrandIconName,
  MCP_FALLBACK_ICON,
  type McpIconName,
  mcpIconUrl,
  type UiIconName,
  uiIconUrl,
} from "../../lib/icons";

interface IconBaseProps {
  /** Size in pixels (default: 24) */
  size?: number;
  /** Extra classes; color classes work on `ui`/`brand` icons (they use currentColor) */
  className?: string;
  style?: CSSProperties;
  "aria-label"?: string;
}

export type IconProps =
  | (IconBaseProps & { category?: "ui"; name: UiIconName })
  | (IconBaseProps & { category: "brand"; name: BrandIconName })
  | (IconBaseProps & { category: "mcp"; name: McpIconName });

/** Parsed SVG documents, shared across every instance of an icon. */
const svgCache = new Map<string, Promise<string>>();

function loadSvg(url: string): Promise<string> {
  let pending = svgCache.get(url);
  if (!pending) {
    pending = fetch(url).then((response) => {
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      return response.text();
    });
    pending.catch(() => svgCache.delete(url));
    svgCache.set(url, pending);
  }
  return pending;
}

/**
 * Elements that must never survive into inline markup: they can execute script,
 * load external/raster content, animate attributes (including `href`), or inject
 * page-level styles. No first-party ui/brand icon uses them (checked against
 * `web/icons`); the multi-color mcp set that uses `<style>` etc. renders via
 * `<img>`, never through `prepareSvg`.
 */
const DANGEROUS_SVG_ELEMENTS = new Set([
  "animate",
  "animatemotion",
  "animatetransform",
  "base",
  "embed",
  "foreignobject",
  "form",
  "iframe",
  "image",
  "link",
  "meta",
  "object",
  "script",
  "set",
  "style",
]);

function isDangerousUrl(value: string): boolean {
  // Browsers strip ASCII whitespace/control characters (including tabs/newlines
  // embedded in the scheme) before resolving a URL, so mirror that first.
  // `data:` is banned too: the inlined ui/brand icons are pure vector shapes
  // and never need it. Fragment references (`#gradient`) are preserved.
  let normalized = "";
  for (const char of value) {
    if ((char.codePointAt(0) ?? 0) > 0x20) normalized += char;
  }
  normalized = normalized.toLowerCase();
  return (
    normalized.startsWith("javascript:") ||
    normalized.startsWith("vbscript:") ||
    normalized.startsWith("data:")
  );
}

/** Strip script-bearing elements, event handlers and dangerous URLs from a parsed SVG. */
function sanitizeSvgDocument(doc: Document): void {
  const visit = (node: Node): void => {
    for (const child of Array.from(node.childNodes)) {
      // PIs (7), CDATA sections (4) and comments (8) have no place in an icon;
      // removing them also closes the XML→HTML reparse mXSS where the serializer
      // emits them raw and the HTML parser breaks out of the SVG context.
      if (child.nodeType === 4 || child.nodeType === 7 || child.nodeType === 8) {
        child.remove();
        continue;
      }
      if (child.nodeType !== 1) continue;
      const element = child as Element;
      const tag = (element.localName ?? element.nodeName).toLowerCase();
      if (DANGEROUS_SVG_ELEMENTS.has(tag)) {
        element.remove();
        continue;
      }
      for (const attr of Array.from(element.attributes)) {
        const name = attr.name.toLowerCase();
        const localName = (attr.localName ?? attr.name).toLowerCase();
        if (
          name.startsWith("on") ||
          ((localName === "href" ||
            localName === "src" ||
            localName === "action" ||
            localName === "formaction") &&
            isDangerousUrl(attr.value)) ||
          (localName === "style" && /javascript:|expression\s*\(|-moz-binding/i.test(attr.value))
        ) {
          element.removeAttribute(attr.name);
        }
      }
      visit(element);
    }
  };
  visit(doc);
}

/**
 * Normalize a fetched SVG: strip dangerous content, delegate sizing to the
 * wrapper so `size` and any width/height class agree, and make the artwork
 * follow `currentColor`.
 */
export function prepareSvg(raw: string): string {
  const doc = new DOMParser().parseFromString(raw, "image/svg+xml");
  const svg = doc.documentElement;
  if (svg.nodeName.toLowerCase() !== "svg") throw new Error("Not an SVG document");

  sanitizeSvgDocument(doc);

  svg.setAttribute("width", "100%");
  svg.setAttribute("height", "100%");
  if (!svg.hasAttribute("preserveAspectRatio")) {
    svg.setAttribute("preserveAspectRatio", "xMidYMid meet");
  }
  svg.setAttribute("focusable", "false");
  svg.setAttribute("aria-hidden", "true");

  const fill = svg.getAttribute("fill");
  if (fill && fill !== "none" && fill !== "currentColor") svg.setAttribute("fill", "currentColor");
  const stroke = svg.getAttribute("stroke");
  if (stroke && stroke !== "currentColor") svg.setAttribute("stroke", "currentColor");

  return new XMLSerializer().serializeToString(svg);
}

/**
 * Custom SVG icon.
 *
 *   <Icon name="agent" />                       // UI icon, inherits text color
 *   <Icon name="policy" size={20} className="text-accent-600" />
 *   <Icon name="github" category="mcp" size={24} />
 *
 * `mcp` logos are multi-color brand artwork; they render through <img> so their
 * embedded styles/ids cannot leak into the page, and swap to a dark-theme
 * variant when needed.
 */
export function Icon(props: IconProps) {
  const { size = 24, className, style, "aria-label": ariaLabel } = props;
  const dark = useIsDark();

  if (props.category === "mcp") {
    return (
      <McpIcon
        name={props.name}
        size={size}
        className={className}
        style={style}
        ariaLabel={ariaLabel}
        dark={dark}
      />
    );
  }

  return (
    <InlineIcon
      url={uiIconUrl(props.category ?? "ui", props.name)}
      size={size}
      className={className}
      style={style}
      ariaLabel={ariaLabel}
    />
  );
}

function McpIcon({
  name,
  size,
  className,
  style,
  ariaLabel,
  dark,
}: {
  name: McpIconName;
  size: number;
  className?: string;
  style?: CSSProperties;
  ariaLabel?: string;
  dark: boolean;
}) {
  const [failed, setFailed] = useState(false);
  const file = failed ? MCP_FALLBACK_ICON : name;

  return (
    <img
      src={mcpIconUrl(file, dark)}
      alt={ariaLabel ?? ""}
      role={ariaLabel ? "img" : undefined}
      aria-hidden={ariaLabel ? undefined : true}
      width={size}
      height={size}
      draggable={false}
      decoding="async"
      onError={() => setFailed(true)}
      className={cn("shrink-0 select-none object-contain", className)}
      style={{ width: size, height: size, ...style }}
    />
  );
}

function InlineIcon({
  url,
  size,
  className,
  style,
  ariaLabel,
}: {
  url: string;
  size: number;
  className?: string;
  style?: CSSProperties;
  ariaLabel?: string;
}) {
  const [raw, setRaw] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    setRaw(null);
    loadSvg(url)
      .then((text) => {
        if (!cancelled) setRaw(text);
      })
      .catch(() => {
        if (!cancelled) setRaw(null);
        if (import.meta.env.DEV) console.warn(`[icons] missing icon: ${url}`);
      });
    return () => {
      cancelled = true;
    };
  }, [url]);

  const html = useMemo(() => {
    if (!raw) return "";
    try {
      return prepareSvg(raw);
    } catch {
      return "";
    }
  }, [raw]);

  return (
    <span
      role={ariaLabel ? "img" : undefined}
      {...(ariaLabel ? { "aria-label": ariaLabel } : null)}
      aria-hidden={ariaLabel ? undefined : true}
      className={cn(
        "inline-flex shrink-0 items-center justify-center align-[-0.125em] [&>svg]:block [&>svg]:h-full [&>svg]:w-full",
        className,
      )}
      style={{ width: size, height: size, lineHeight: 1, ...style }}
      // biome-ignore lint/security/noDangerouslySetInnerHtml: `html` is prepareSvg output from the first-party ui/brand icon set only (web/icons), with scripts, event handlers and dangerous URLs stripped before injection
      dangerouslySetInnerHTML={{ __html: html }}
    />
  );
}

export default Icon;
