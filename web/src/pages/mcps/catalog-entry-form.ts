import type { McpCatalogEntryOut } from "../../api/types";

/** Mirrors the backend key rule (2-100 lowercase letters, digits, - or _). */
export const CATALOG_KEY_PATTERN = /^[a-z0-9][a-z0-9_-]{1,99}$/;

export interface CatalogEnvDraft {
  /** Stable React key for the dynamic row (never the array index). */
  uid: string;
  name: string;
  description: string;
  required: boolean;
  default: string;
  secret: boolean;
}

export interface CatalogHeaderDraft {
  /** Stable React key for the dynamic row (never the array index). */
  uid: string;
  name: string;
  value: string;
}

let nextRowUid = 0;

function newRowUid(): string {
  nextRowUid += 1;
  return `row-${nextRowUid}`;
}

/** New env row, matching the backend model defaults (required: true). */
export function newCatalogEnvRow(): CatalogEnvDraft {
  return {
    uid: newRowUid(),
    name: "",
    description: "",
    required: true,
    default: "",
    secret: false,
  };
}

export function newCatalogHeaderRow(): CatalogHeaderDraft {
  return { uid: newRowUid(), name: "", value: "" };
}

export interface CatalogEntryDraft {
  key: string;
  name: string;
  description: string;
  image: string;
  /** One command argument per line. */
  commandText: string;
  env: CatalogEnvDraft[];
  persistent: boolean;
  dataPath: string;
  /** JSON object: tool name -> annotation -> boolean. */
  toolAnnotations: string;
  transport: "stdio" | "http";
  containerPort: string;
  path: string;
  publish: boolean;
  network: string;
  disableNetwork: boolean;
  headers: CatalogHeaderDraft[];
  highPrivilege: boolean;
}

export function emptyCatalogEntryDraft(): CatalogEntryDraft {
  return {
    key: "",
    name: "",
    description: "",
    image: "",
    commandText: "",
    env: [],
    persistent: false,
    dataPath: "",
    toolAnnotations: "",
    transport: "stdio",
    containerPort: "",
    path: "/mcp",
    publish: true,
    network: "",
    disableNetwork: false,
    headers: [],
    highPrivilege: false,
  };
}

export function catalogEntryDraft(entry?: McpCatalogEntryOut): CatalogEntryDraft {
  if (!entry) return emptyCatalogEntryDraft();
  const annotations = entry.tool_annotations ?? {};
  return {
    key: entry.key,
    name: entry.name,
    description: entry.description ?? "",
    image: entry.image,
    commandText: (entry.command ?? []).join("\n"),
    env: (entry.env ?? []).map((item) => ({
      uid: newRowUid(),
      name: item.name,
      description: item.description ?? "",
      required: item.required,
      default: item.default ?? "",
      secret: item.secret ?? false,
    })),
    persistent: entry.persistent ?? false,
    dataPath: entry.data_path ?? "",
    toolAnnotations:
      Object.keys(annotations).length > 0 ? JSON.stringify(annotations, null, 2) : "",
    transport: entry.transport === "http" ? "http" : "stdio",
    containerPort: entry.container_port == null ? "" : String(entry.container_port),
    path: entry.path ?? "/mcp",
    publish: entry.publish ?? true,
    network: entry.network ?? "",
    disableNetwork: entry.disable_network ?? false,
    headers: Object.entries(entry.headers ?? {}).map(([name, value]) => ({
      uid: newRowUid(),
      name,
      value,
    })),
    highPrivilege: entry.high_privilege ?? false,
  };
}

function parseToolAnnotations(text: string): {
  value?: Record<string, Record<string, boolean>>;
  error?: string;
} {
  if (!text.trim()) return { value: {} };
  let parsed: unknown;
  try {
    parsed = JSON.parse(text);
  } catch {
    return { error: "Tool annotations must be valid JSON." };
  }
  if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
    return { error: "Tool annotations must be a JSON object." };
  }
  const value: Record<string, Record<string, boolean>> = {};
  for (const [tool, annotations] of Object.entries(parsed)) {
    if (typeof annotations !== "object" || annotations === null || Array.isArray(annotations)) {
      return { error: `Annotations for "${tool}" must be a JSON object.` };
    }
    const row: Record<string, boolean> = {};
    for (const [name, enabled] of Object.entries(annotations)) {
      if (typeof enabled !== "boolean") {
        return { error: `Annotation "${tool}.${name}" must be true or false.` };
      }
      row[name] = enabled;
    }
    value[tool] = row;
  }
  return { value };
}

function activeEnvRow(row: CatalogEnvDraft): boolean {
  return (
    row.name.trim() !== "" ||
    row.description.trim() !== "" ||
    row.default !== "" ||
    row.required ||
    row.secret
  );
}

function activeHeaderRow(row: CatalogHeaderDraft): boolean {
  return row.name.trim() !== "" || row.value !== "";
}

/** Whitespace or control characters, mirroring the backend validators. */
function hasForbiddenChars(value: string): boolean {
  return [...value].some(
    (ch) => /\s/.test(ch) || ch.charCodeAt(0) < 0x20 || ch.charCodeAt(0) === 0x7f,
  );
}

/**
 * Client-side mirror of the catalog write schema. The backend stays
 * authoritative; this only catches the documented rules before a round trip.
 */
export function validateCatalogEntryDraft(draft: CatalogEntryDraft): Record<string, string> {
  const errors: Record<string, string> = {};
  const key = draft.key.trim();
  if (!key) {
    errors.key = "Key is required.";
  } else if (!CATALOG_KEY_PATTERN.test(key)) {
    errors.key =
      "Key must be 2-100 lowercase letters, digits, hyphens or underscores, starting with a letter or digit.";
  }
  if (!draft.name.trim()) errors.name = "Name is required.";
  const image = draft.image.trim();
  if (!image) {
    errors.image = "Image is required.";
  } else if (hasForbiddenChars(image) || image.startsWith("-")) {
    errors.image = "Enter a valid image reference (no whitespace; cannot start with '-').";
  }

  const envNames = new Set<string>();
  draft.env.forEach((row, index) => {
    if (!activeEnvRow(row)) return;
    const name = row.name.trim();
    if (!name) {
      errors[`env-${index}-name`] = "Env var name is required.";
    } else if (envNames.has(name)) {
      errors[`env-${index}-name`] = `Duplicate env var "${name}".`;
    } else {
      envNames.add(name);
    }
    if (row.secret && row.default !== "") {
      errors[`env-${index}-default`] = "A secret env var cannot declare a default.";
    }
  });

  const port = draft.containerPort.trim();
  if (draft.transport === "http" && !port) {
    errors.containerPort = "Container port is required for HTTP transport.";
  } else if (port) {
    const parsed = Number(port);
    if (!Number.isInteger(parsed) || parsed < 1 || parsed > 65535) {
      errors.containerPort = "Container port must be an integer from 1 to 65535.";
    }
  }
  if (draft.transport === "http" && draft.disableNetwork) {
    errors.disableNetwork = "Disable network is not supported for HTTP transport.";
  }
  if (draft.transport === "http" && ["egress", "proxied"].includes(draft.network.trim())) {
    errors.network =
      "HTTP entries cannot use the egress or proxied tiers; use the gateway network.";
  }
  const dataPath = draft.dataPath.trim();
  if (dataPath) {
    if (!dataPath.startsWith("/")) {
      errors.dataPath = "Data path must be an absolute path starting with '/'.";
    } else if (dataPath.includes(",")) {
      errors.dataPath = "Data path cannot contain commas.";
    } else if (hasForbiddenChars(dataPath)) {
      errors.dataPath = "Data path cannot contain whitespace or control characters.";
    }
  }

  const headerNames = new Set<string>();
  draft.headers.forEach((row, index) => {
    if (!activeHeaderRow(row)) return;
    const name = row.name.trim();
    if (!name) {
      errors[`header-${index}-name`] = "Header name is required.";
    } else if (headerNames.has(name.toLowerCase())) {
      errors[`header-${index}-name`] = `Duplicate header "${name}".`;
    } else {
      headerNames.add(name.toLowerCase());
    }
  });

  const annotations = parseToolAnnotations(draft.toolAnnotations);
  if (annotations.error) errors.toolAnnotations = annotations.error;
  return errors;
}

/** Build the API payload from a validated draft. */
export function catalogEntryFromDraft(draft: CatalogEntryDraft): McpCatalogEntryOut {
  const annotations = parseToolAnnotations(draft.toolAnnotations).value ?? {};
  const port = draft.containerPort.trim();
  const parsedPort = Number(port);
  return {
    key: draft.key.trim(),
    name: draft.name.trim(),
    description: draft.description.trim(),
    image: draft.image.trim(),
    command: draft.commandText
      .split(/\r?\n/)
      .map((part) => part.trim())
      .filter(Boolean),
    env: draft.env
      .filter((row) => row.name.trim() !== "")
      .map((row) => ({
        name: row.name.trim(),
        description: row.description.trim(),
        required: row.required,
        // The text field treats an empty default as "no default" (null); the
        // backend distinguishes "" from None only to force an empty value,
        // which this input cannot express.
        default: row.default === "" ? null : row.default,
        secret: row.secret,
      })),
    persistent: draft.persistent,
    data_path: draft.dataPath.trim() || null,
    tool_annotations: annotations,
    transport: draft.transport,
    container_port: port && Number.isInteger(parsedPort) ? parsedPort : null,
    path: draft.path.trim() || "/mcp",
    publish: draft.publish,
    network: draft.network.trim() || null,
    disable_network: draft.disableNetwork,
    headers: Object.fromEntries(
      draft.headers
        .filter((row) => row.name.trim() !== "")
        .map((row) => [row.name.trim(), row.value]),
    ),
    high_privilege: draft.highPrivilege,
  };
}
