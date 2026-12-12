import { describe, expect, it } from "vitest";
import { parseDocsFrontmatter } from "./frontmatter";

const SOURCE = "docs/content/example.md";

describe("parseDocsFrontmatter", () => {
  it("parses a valid block, unquotes values, and strips the frontmatter from the body", () => {
    const { meta, body } = parseDocsFrontmatter(
      '---\ntitle: "Getting started"\nsection: getting-started\norder: 3\n---\n# Hello\nBody.\n',
      SOURCE,
    );
    expect(meta).toEqual({ title: "Getting started", section: "getting-started", order: 3 });
    expect(body).toBe("# Hello\nBody.\n");
  });

  it("accepts single-quoted values, CRLF line endings, and an empty section (overview page)", () => {
    const { meta, body } = parseDocsFrontmatter(
      "---\r\ntitle: 'Overview'\r\nsection: \r\norder: 0\r\n---\r\nBody",
      SOURCE,
    );
    expect(meta).toEqual({ title: "Overview", section: "", order: 0 });
    expect(body).toBe("Body");
  });

  it("unescapes the quote character inside a quoted value", () => {
    const { meta } = parseDocsFrontmatter(
      '---\ntitle: "Say \\"hi\\""\nsection: s\norder: 1\n---\n',
      SOURCE,
    );
    expect(meta.title).toBe('Say "hi"');
  });

  it("skips blank lines inside the block", () => {
    const { meta } = parseDocsFrontmatter(
      "---\ntitle: T\n\nsection: s\n\norder: 2\n---\nbody",
      SOURCE,
    );
    expect(meta).toEqual({ title: "T", section: "s", order: 2 });
  });

  it("later duplicate keys win", () => {
    const { meta } = parseDocsFrontmatter(
      "---\ntitle: First\ntitle: Second\nsection: s\norder: 1\n---\nbody",
      SOURCE,
    );
    expect(meta.title).toBe("Second");
  });

  it("throws when the frontmatter block is missing", () => {
    expect(() => parseDocsFrontmatter("# No frontmatter\n", SOURCE)).toThrow(
      `${SOURCE}: missing frontmatter block`,
    );
    expect(() => parseDocsFrontmatter("", SOURCE)).toThrow("missing frontmatter block");
  });

  it("throws on a malformed frontmatter line", () => {
    expect(() =>
      parseDocsFrontmatter("---\ntitle without colon\nsection: s\norder: 1\n---\nbody", SOURCE),
    ).toThrow(`${SOURCE}: malformed frontmatter line "title without colon"`);
  });

  it("throws when title or section is missing, or title is empty", () => {
    expect(() => parseDocsFrontmatter("---\nsection: s\norder: 1\n---\nbody", SOURCE)).toThrow(
      "frontmatter needs a non-empty title",
    );
    expect(() =>
      parseDocsFrontmatter("---\ntitle: \nsection: s\norder: 1\n---\nbody", SOURCE),
    ).toThrow("frontmatter needs a non-empty title");
    expect(() => parseDocsFrontmatter("---\ntitle: T\norder: 1\n---\nbody", SOURCE)).toThrow(
      "frontmatter needs a section",
    );
  });

  it("throws when order is missing or not an integer", () => {
    expect(() => parseDocsFrontmatter("---\ntitle: T\nsection: s\n---\nbody", SOURCE)).toThrow(
      "frontmatter order must be an integer",
    );
    expect(() =>
      parseDocsFrontmatter("---\ntitle: T\nsection: s\norder: 1.5\n---\nbody", SOURCE),
    ).toThrow("frontmatter order must be an integer");
    expect(() =>
      parseDocsFrontmatter("---\ntitle: T\nsection: s\norder: soon\n---\nbody", SOURCE),
    ).toThrow("frontmatter order must be an integer");
  });
});
