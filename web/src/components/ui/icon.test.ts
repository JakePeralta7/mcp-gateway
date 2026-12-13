import { describe, expect, it } from "vitest";
import { prepareSvg } from "./icon";

describe("prepareSvg", () => {
  it("strips script, event handlers, foreignObject and dangerous URLs from hostile SVG", () => {
    const hostile = [
      '<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)" fill="red">',
      "<script>alert(1)</script>",
      '<foreignObject><body xmlns="http://www.w3.org/1999/xhtml">x</body></foreignObject>',
      '<a href="javascript:alert(1)" onclick="alert(1)">',
      '<path d="M0 0h24v24H0z" onmouseover="alert(1)" />',
      "</a>",
      '<a href="  JaVaScRiPt:alert(1)"><circle cx="1" cy="1" r="1" /></a>',
      '<a xmlns:xlink="http://www.w3.org/1999/xlink" xlink:href="javascript:alert(2)"><rect x="0" y="0" width="1" height="1" /></a>',
      '<image href="data:image/png;base64,iVBORw0KGgo=" />',
      '<use href="data:image/svg+xml;base64,PHNjcmlwdD5hbGVydCgxKTwvc2NyaXB0Pg==" />',
      "<style>.x{fill:url(javascript:alert(1))}</style>",
      '<animate attributeName="href" values="javascript:alert(1)" />',
      "</svg>",
    ].join("");

    const output = prepareSvg(hostile).toLowerCase();

    expect(output).not.toContain("<script");
    expect(output).not.toContain("onload");
    expect(output).not.toContain("foreignobject");
    expect(output).not.toContain("onclick");
    expect(output).not.toContain("onmouseover");
    expect(output).not.toContain("javascript:");
    expect(output).not.toContain("data:image");
    expect(output).not.toContain("<style");
    expect(output).not.toContain("<animate");
    expect(output).not.toContain("<image");
    // Legitimate artwork and the existing root-fill normalization survive.
    expect(output).toContain('d="m0 0h24v24h0z"');
    expect(output).toContain('fill="currentcolor"');
  });

  it("preserves benign first-party artwork, including fragment references", () => {
    const benign = [
      '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5">',
      '<defs><linearGradient id="g"><stop offset="0" stop-color="white" /></linearGradient></defs>',
      '<use href="#g" />',
      '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z" />',
      '<circle cx="12" cy="12" r="2" fill="currentColor" stroke="none" />',
      "</svg>",
    ].join("");

    const output = prepareSvg(benign);

    expect(output).toContain('viewBox="0 0 24 24"');
    expect(output).toContain('href="#g"');
    expect(output).toContain('stop-color="white"');
    expect(output).toContain("M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z");
    expect(output).toContain('width="100%"');
  });
});
