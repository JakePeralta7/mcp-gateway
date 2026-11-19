import { Link } from "@tanstack/react-router";
import type { ReactNode } from "react";

/** Router link to a docs page; the empty slug is the overview page. */
export function DocsLink({
  slug,
  className,
  onClick,
  children,
}: {
  slug: string;
  className?: string;
  onClick?: () => void;
  children: ReactNode;
}) {
  if (!slug) {
    return (
      <Link to="/docs" className={className} onClick={onClick}>
        {children}
      </Link>
    );
  }
  return (
    <Link
      to="/docs/$"
      params={{ _splat: slug }}
      className={className}
      onClick={onClick}
    >
      {children}
    </Link>
  );
}
