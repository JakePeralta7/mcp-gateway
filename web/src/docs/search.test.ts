import { describe, expect, it } from "vitest";
import { DOCS_SLUGS } from "./content";
import { searchDocs } from "./search";

describe("searchDocs", () => {
  it("returns no results for an empty or whitespace-only query", () => {
    expect(searchDocs("")).toEqual([]);
    expect(searchDocs("   \n\t ")).toEqual([]);
  });

  it("returns no results for a term that appears nowhere in the docs", () => {
    expect(searchDocs("zzqqxxnp")).toEqual([]);
  });

  it("finds pages by a body term and returns slug/title/snippet triples", () => {
    const results = searchDocs("clickhouse");
    expect(results.length).toBeGreaterThan(0);
    for (const result of results) {
      expect(DOCS_SLUGS).toContain(result.slug);
      expect(result.title.length).toBeGreaterThan(0);
      expect(result.snippet.length).toBeGreaterThan(0);
    }
  });

  it("includes the database operations page for a ClickHouse query", () => {
    const slugs = searchDocs("clickhouse").map((result) => result.slug);
    expect(slugs).toContain("operations/database");
  });

  it("snippets are centred on the first query term when it occurs in the body", () => {
    const [first] = searchDocs("clickhouse");
    expect(first?.snippet.toLowerCase()).toContain("clickhouse");
  });

  it("matches case-insensitively and across multiple terms", () => {
    const upper = searchDocs("CLICKHOUSE");
    const multi = searchDocs("clickhouse audit");
    expect(upper.length).toBeGreaterThan(0);
    expect(multi.length).toBeGreaterThan(0);
    const multiSlugs = new Set(multi.map((result) => result.slug));
    // Every multi-term hit must also be reachable by one of its terms alone.
    for (const result of multi) {
      const singleHits = new Set(
        [...searchDocs("clickhouse"), ...searchDocs("audit")].map((r) => r.slug),
      );
      expect(singleHits.has(result.slug)).toBe(true);
      expect(multiSlugs.has(result.slug)).toBe(true);
    }
  });

  it("respects the limit", () => {
    expect(searchDocs("gateway", 1)).toHaveLength(1);
    expect(searchDocs("gateway", 3).length).toBeLessThanOrEqual(3);
  });
});
