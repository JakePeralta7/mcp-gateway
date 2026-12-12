import { cn } from "@ui/lib/cn";
import { type CSSProperties, useEffect, useMemo, useState } from "react";
import {
  type BrandIconName,
  MCP_FALLBACK_ICON,
  type McpIconName,
  mcpIconUrl,
  type UiIconName,
  uiIconUrl,
} from "../../lib/icons";
import { useIsDark } from "../../lib/theme";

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
 * Normalize a fetched SVG: sizing is delegated to the wrapper so `size` and any
 * width/height class agree, and the artwork follows `currentColor`.
 */
function prepareSvg(raw: string): string {
  const doc = new DOMParser().parseFromString(raw, "image/svg+xml");
  const svg = doc.documentElement;
  if (svg.nodeName.toLowerCase() !== "svg") throw new Error("Not an SVG document");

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
      dangerouslySetInnerHTML={{ __html: html }}
    />
  );
}

export default Icon;
