import { isValidElement } from "react";
import { describe, expect, it } from "vitest";
import { componentsFor, resolveHref } from "./markdown";

describe("resolveHref", () => {
  it("passes external and anchor links through unchanged", () => {
    expect(resolveHref("https://example.com/page.md", "getting-started/quickstart")).toBe(
      "https://example.com/page.md",
    );
    expect(resolveHref("http://localhost:8001/docs", "index")).toBe("http://localhost:8001/docs");
    expect(resolveHref("#some-heading", "getting-started/quickstart")).toBe("#some-heading");
  });

  it("resolves a sibling .md link against the current page's directory", () => {
    expect(resolveHref("bootstrap.md", "getting-started/quickstart")).toBe(
      "/docs/getting-started/bootstrap",
    );
    expect(resolveHref("page.md", "index")).toBe("/docs/page");
    expect(resolveHref("page.md", "")).toBe("/docs/page");
  });

  it("resolves .. and . segments relative to the current directory", () => {
    expect(resolveHref("../operations/database.md", "getting-started/quickstart")).toBe(
      "/docs/operations/database",
    );
    expect(resolveHref("./bootstrap.md", "getting-started/quickstart")).toBe(
      "/docs/getting-started/bootstrap",
    );
    // Popping past the root clamps instead of escaping the /docs prefix.
    expect(resolveHref("../../etc.md", "getting-started/quickstart")).toBe("/docs/etc");
  });

  it("treats a leading-slash .md link as site-root absolute", () => {
    expect(resolveHref("/operations/database.md", "getting-started/quickstart")).toBe(
      "/docs/operations/database",
    );
    expect(resolveHref("/index.md", "getting-started/quickstart")).toBe("/docs/");
  });

  it("maps index pages to their section landing slug", () => {
    expect(resolveHref("index.md", "getting-started/quickstart")).toBe("/docs/getting-started");
    expect(resolveHref("operations/index.md", "getting-started/quickstart")).toBe(
      "/docs/getting-started/operations",
    );
    expect(resolveHref("index.md", "")).toBe("/docs/");
  });

  it("leaves non-.md hrefs untouched", () => {
    expect(resolveHref("/api/healthz", "getting-started/quickstart")).toBe("/api/healthz");
    expect(resolveHref("mailto:ops@example.com", "index")).toBe("mailto:ops@example.com");
    expect(resolveHref("page.md#anchor", "getting-started/quickstart")).toBe("page.md#anchor");
  });
});

describe("componentsFor", () => {
  function internalSlugFor(baseSlug: string, href: string): string {
    // react-markdown types anchor entries as ComponentType (which includes
    // class components); the factory always returns a function component.
    const Anchor = componentsFor(baseSlug).a as
      | ((props: { href: string; children: string }) => unknown)
      | undefined;
    if (typeof Anchor !== "function") throw new Error("expected a function component");
    const element = Anchor({ href, children: "link" });
    if (!isValidElement(element)) throw new Error("expected a React element");
    return (element.props as { slug?: string }).slug ?? "";
  }

  it("closes over the base slug instead of a shared global", () => {
    // Two factories interleaved: each keeps its own base slug, so a second
    // page rendering cannot change how the first page's links resolve.
    const first = componentsFor("getting-started/quickstart");
    const second = componentsFor("operations/database");
    expect(typeof first.a).toBe("function");
    expect(typeof second.a).toBe("function");
    expect(internalSlugFor("getting-started/quickstart", "bootstrap.md")).toBe(
      "getting-started/bootstrap",
    );
    expect(internalSlugFor("operations/database", "bootstrap.md")).toBe("operations/bootstrap");
  });
});
