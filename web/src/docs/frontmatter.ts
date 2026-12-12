/**
 * The small frontmatter dialect used by the Markdown pages in `docs/content`.
 *
 * A docs page owns its sidebar title, section, and order in one place: the
 * Markdown file. The browser and the `check:docs` gate both parse this shape.
 */

export interface DocsFrontmatter {
  title: string;
  section: string;
  order: number;
}

export interface ParsedDocsPage {
  meta: DocsFrontmatter;
  body: string;
}

function unquote(value: string): string {
  if (
    value.length >= 2 &&
    ((value.startsWith('"') && value.endsWith('"')) ||
      (value.startsWith("'") && value.endsWith("'")))
  ) {
    const quote = value[0];
    return value
      .slice(1, -1)
      .split("\\" + quote)
      .join(quote);
  }
  return value;
}

/** Parse and strip the leading frontmatter block from a raw Markdown page. */
export function parseDocsFrontmatter(raw: string, source: string): ParsedDocsPage {
  const match = raw.match(/^---\r?\n([\s\S]*?)\r?\n---\r?\n?/);
  if (!match) {
    throw new Error(`${source}: missing frontmatter block`);
  }

  const values = new Map<string, string>();
  for (const line of match[1].split(/\r?\n/)) {
    if (!line.trim()) continue;
    const field = line.match(/^([A-Za-z_]+):\s*(.*)$/);
    if (!field) {
      throw new Error(`${source}: malformed frontmatter line ${JSON.stringify(line)}`);
    }
    values.set(field[1], unquote(field[2].trim()));
  }

  const title = values.get("title");
  const section = values.get("section");
  const order = Number(values.get("order"));
  if (!title) throw new Error(`${source}: frontmatter needs a non-empty title`);
  if (section === undefined) throw new Error(`${source}: frontmatter needs a section`);
  if (!Number.isInteger(order)) throw new Error(`${source}: frontmatter order must be an integer`);

  return {
    meta: { title, section, order },
    body: raw.slice(match[0].length),
  };
}
