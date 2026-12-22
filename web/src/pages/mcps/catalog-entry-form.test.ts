import { describe, expect, it } from "vitest";
import type { McpCatalogEntryOut } from "../../api/types";
import {
  catalogEntryDraft,
  catalogEntryFromDraft,
  emptyCatalogEntryDraft,
  validateCatalogEntryDraft,
} from "./catalog-entry-form";

function entry(overrides: Partial<McpCatalogEntryOut> = {}): McpCatalogEntryOut {
  return {
    key: "alpha",
    name: "Alpha",
    description: "Alpha MCP",
    image: "example/alpha:1.0.0",
    command: ["--flag", "value"],
    env: [
      {
        name: "TOKEN",
        description: "credential",
        required: true,
        default: null,
        secret: true,
      },
    ],
    persistent: true,
    data_path: "/data",
    tool_annotations: { default: { readOnlyHint: false }, get_item: { readOnlyHint: true } },
    transport: "http",
    container_port: 8080,
    path: "/mcp",
    publish: true,
    network: "proxied",
    disable_network: false,
    headers: { "X-Header": "literal-value" },
    high_privilege: true,
    ...overrides,
  };
}

describe("catalogEntryDraft", () => {
  it("round-trips every entry field through the draft and payload", () => {
    const draft = catalogEntryDraft(entry());
    expect(draft.key).toBe("alpha");
    expect(draft.commandText).toBe("--flag\nvalue");
    expect(draft.transport).toBe("http");
    expect(draft.containerPort).toBe("8080");
    expect(draft.headers).toEqual([
      { uid: expect.any(String), name: "X-Header", value: "literal-value" },
    ]);
    expect(draft.toolAnnotations).toContain("readOnlyHint");

    const payload = catalogEntryFromDraft(draft);
    expect(payload).toMatchObject({
      key: "alpha",
      name: "Alpha",
      description: "Alpha MCP",
      image: "example/alpha:1.0.0",
      command: ["--flag", "value"],
      persistent: true,
      data_path: "/data",
      transport: "http",
      container_port: 8080,
      path: "/mcp",
      publish: true,
      network: "proxied",
      disable_network: false,
      high_privilege: true,
      headers: { "X-Header": "literal-value" },
    });
    expect(payload.env).toEqual([
      {
        name: "TOKEN",
        description: "credential",
        required: true,
        default: null,
        secret: true,
      },
    ]);
    expect(payload.tool_annotations).toEqual({
      default: { readOnlyHint: false },
      get_item: { readOnlyHint: true },
    });
  });

  it("starts empty when there is no entry", () => {
    expect(catalogEntryDraft()).toEqual(emptyCatalogEntryDraft());
  });
});

describe("validateCatalogEntryDraft", () => {
  it("accepts a minimal valid stdio entry", () => {
    const draft = {
      ...emptyCatalogEntryDraft(),
      key: "alpha",
      name: "Alpha",
      image: "example/a:1",
    };
    expect(validateCatalogEntryDraft(draft)).toEqual({});
  });

  it("rejects an invalid key, missing name and image", () => {
    const errors = validateCatalogEntryDraft(emptyCatalogEntryDraft());
    expect(errors.key).toBeDefined();
    expect(errors.name).toBe("Name is required.");
    expect(errors.image).toBe("Image is required.");

    const badKey = validateCatalogEntryDraft({
      ...emptyCatalogEntryDraft(),
      key: "Bad Key",
      name: "Alpha",
      image: "example/a:1",
    });
    expect(badKey.key).toContain("lowercase letters");
  });

  it("rejects a secret env default and duplicate env names", () => {
    const draft = emptyCatalogEntryDraft();
    draft.key = "alpha";
    draft.name = "Alpha";
    draft.image = "example/a:1";
    draft.env = [
      {
        uid: "row-1",
        name: "TOKEN",
        description: "",
        required: true,
        default: "abc",
        secret: true,
      },
      { uid: "row-2", name: "TOKEN", description: "", required: false, default: "", secret: false },
    ];
    const errors = validateCatalogEntryDraft(draft);
    expect(errors["env-0-default"]).toBe("A secret env var cannot declare a default.");
    expect(errors["env-1-name"]).toBe('Duplicate env var "TOKEN".');
  });

  it("mirrors HTTP transport rules (port, disable_network, egress tier)", () => {
    const draft = {
      ...emptyCatalogEntryDraft(),
      key: "alpha",
      name: "Alpha",
      image: "example/a:1",
      transport: "http" as const,
      disableNetwork: true,
      network: "egress",
    };
    const errors = validateCatalogEntryDraft(draft);
    expect(errors.containerPort).toBe("Container port is required for HTTP transport.");
    expect(errors.disableNetwork).toBe("Disable network is not supported for HTTP transport.");
    expect(errors.network).toContain("cannot use the egress or proxied tiers");
  });

  it("rejects a non-absolute data path and malformed tool annotations", () => {
    const draft = {
      ...emptyCatalogEntryDraft(),
      key: "alpha",
      name: "Alpha",
      image: "example/a:1",
      dataPath: "data",
      toolAnnotations: '{"default": {"readOnlyHint": "yes"}}',
    };
    const errors = validateCatalogEntryDraft(draft);
    expect(errors.dataPath).toContain("absolute path");
    expect(errors.toolAnnotations).toContain("true or false");
  });

  it("rejects data paths with whitespace or control characters (backend mirror)", () => {
    const base = {
      ...emptyCatalogEntryDraft(),
      key: "alpha",
      name: "Alpha",
      image: "example/a:1",
    };
    expect(validateCatalogEntryDraft({ ...base, dataPath: "/data path" }).dataPath).toContain(
      "whitespace or control characters",
    );
    expect(validateCatalogEntryDraft({ ...base, dataPath: "/data\tpath" }).dataPath).toContain(
      "whitespace or control characters",
    );
    expect(validateCatalogEntryDraft({ ...base, dataPath: "/data/path" }).dataPath).toBeUndefined();
  });

  it("collapses an empty env default to null (documented UI behavior)", () => {
    const draft = {
      ...emptyCatalogEntryDraft(),
      key: "alpha",
      name: "Alpha",
      image: "example/a:1",
      env: [
        {
          uid: "row-1",
          name: "OPTIONAL",
          description: "",
          required: false,
          default: "",
          secret: false,
        },
      ],
    };
    const payload = catalogEntryFromDraft(draft);
    expect(payload.env).toHaveLength(1);
    expect(payload.env?.[0]?.default).toBeNull();
  });

  it.each(["none", "egress", "proxied", "mcp-gateway-net"])(
    "round-trips the %s network tier through the draft and payload",
    (network) => {
      const draft = catalogEntryDraft(entry({ network }));
      expect(draft.network).toBe(network);
      expect(catalogEntryFromDraft(draft).network).toBe(network);
    },
  );
});
