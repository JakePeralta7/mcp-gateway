import { zipSync } from "fflate";
import { describe, expect, it } from "vitest";
import {
  readSkillFolder,
  readSkillZip,
  rewriteSkillFrontmatter,
  type SkillBundle,
  skillBodyFromBundle,
} from "./skill-bundle";

const MANIFEST = "---\nname: \"demo\"\ndescription: 'A demo skill'\n---\n# Demo\n";

function folderFile(relativePath: string, content: string | Uint8Array): File {
  const bytes = typeof content === "string" ? new TextEncoder().encode(content) : content;
  const file = new File([bytes.buffer as ArrayBuffer], relativePath.split("/").pop() ?? "file", {
    type: "application/octet-stream",
  });
  Object.defineProperty(file, "webkitRelativePath", { value: relativePath });
  return file;
}

describe("rewriteSkillFrontmatter", () => {
  it("replaces existing name/description with JSON-quoted values and keeps the rest", () => {
    const rewritten = rewriteSkillFrontmatter(MANIFEST, "renamed", 'Has "quotes"');
    expect(rewritten).toBe('---\nname: "renamed"\ndescription: "Has \\"quotes\\""\n---\n# Demo\n');
  });

  it("inserts missing keys at the top of the frontmatter block", () => {
    const rewritten = rewriteSkillFrontmatter("---\nlicense: MIT\n---\nBody", "n", "d");
    expect(rewritten).toBe('---\ndescription: "d"\nname: "n"\nlicense: MIT\n---\nBody');
  });

  it("leaves a manifest without frontmatter untouched", () => {
    expect(rewriteSkillFrontmatter("# No frontmatter\n", "n", "d")).toBe("# No frontmatter\n");
  });
});

describe("readSkillFolder", () => {
  it("decodes quoted frontmatter, strips the wrapping folder, and sorts files", async () => {
    const bundle = await readSkillFolder([
      folderFile("demo/SKILL.md", MANIFEST),
      folderFile("demo/scripts/run.sh", "echo hi\n"),
      folderFile("demo/README.md", "# readme\n"),
    ]);
    expect(bundle.errors).toEqual([]);
    expect(bundle.warnings).toEqual([]);
    expect(bundle.name).toBe("demo");
    expect(bundle.description).toBe("A demo skill");
    expect(bundle.manifest).toBe(MANIFEST);
    expect(bundle.files.map((file) => file.path)).toEqual(["README.md", "scripts/run.sh"]);
  });

  it("skips hidden files with a warning", async () => {
    const bundle = await readSkillFolder([
      folderFile("demo/SKILL.md", MANIFEST),
      folderFile("demo/.DS_Store", "junk"),
    ]);
    expect(bundle.errors).toEqual([]);
    expect(bundle.warnings).toEqual(["Skipped .DS_Store: hidden or archive metadata file"]);
    expect(bundle.files).toEqual([]);
  });

  it("errors on an invalid path (spaces are outside the allow-pattern)", async () => {
    const bundle = await readSkillFolder([
      folderFile("demo/SKILL.md", MANIFEST),
      folderFile("demo/bad name.txt", "x"),
    ]);
    expect(bundle.errors).toEqual(["Invalid file path: bad name.txt"]);
  });

  it("errors when SKILL.md is missing, and when its frontmatter lacks name/description", async () => {
    const noManifest = await readSkillFolder([folderFile("demo/a.txt", "x")]);
    expect(noManifest.errors).toEqual(["No SKILL.md found in the bundle"]);

    const bare = await readSkillFolder([folderFile("demo/SKILL.md", "# no frontmatter\n")]);
    expect(bare.errors).toEqual(["SKILL.md frontmatter needs a name and description"]);
  });

  it("errors on duplicate file paths and skips binary (non-UTF-8) content with a warning", async () => {
    const samePath = await readSkillFolder([
      folderFile("demo/SKILL.md", MANIFEST),
      folderFile("demo/a.txt", "one"),
      folderFile("demo/a.txt", "two"),
    ]);
    expect(samePath.errors).toEqual(["Duplicate file path: a.txt"]);

    const binary = await readSkillFolder([
      folderFile("demo/SKILL.md", MANIFEST),
      folderFile("demo/blob.bin", new Uint8Array([0xff, 0xfe, 0x00, 0x9f])),
    ]);
    expect(binary.warnings).toEqual(["Skipped blob.bin: binary content is not supported"]);
    expect(binary.files).toEqual([]);
  });
});

describe("readSkillZip", () => {
  it("parses a zipped skill directory", async () => {
    const zipped = zipSync({
      "demo/SKILL.md": new TextEncoder().encode(MANIFEST),
      "demo/notes.txt": new TextEncoder().encode("notes"),
    });
    const bundle = await readSkillZip(new File([zipped.buffer as ArrayBuffer], "demo.zip"));
    expect(bundle.errors).toEqual([]);
    expect(bundle.name).toBe("demo");
    expect(bundle.files).toEqual([{ path: "notes.txt", content: "notes" }]);
  });

  it("reports a friendly error for an unreadable archive", async () => {
    const bundle = await readSkillZip(new File(["not a zip"], "bad.zip"));
    expect(bundle.errors).toEqual(["Could not read the ZIP file. Is it a valid archive?"]);
    expect(bundle.files).toEqual([]);
  });
});

describe("skillBodyFromBundle", () => {
  it("rewrites the manifest frontmatter and copies files (no aliasing)", () => {
    const bundle: SkillBundle = {
      manifest: MANIFEST,
      name: "demo",
      description: "A demo skill",
      files: [{ path: "a.txt", content: "alpha" }],
      warnings: [],
      errors: [],
    };
    const body = skillBodyFromBundle(bundle, "renamed", "New desc", 4, true, false);
    expect(body).toEqual({
      workspace_id: 4,
      is_global: true,
      name: "renamed",
      description: "New desc",
      manifest: '---\nname: "renamed"\ndescription: "New desc"\n---\n# Demo\n',
      files: [{ path: "a.txt", content: "alpha" }],
      enabled: false,
    });
    expect(body.files[0]).not.toBe(bundle.files[0]);
  });
});
