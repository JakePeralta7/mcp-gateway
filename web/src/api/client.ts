export class ApiError extends Error {
  status: number;
  detail: string;
  /** Raw structured detail when the API returns an object (e.g. catalog blockers). */
  data?: unknown;

  constructor(status: number, detail: string, data?: unknown) {
    super(detail);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
    this.data = data;
  }
}

const API_BASE = import.meta.env.VITE_API_BASE ?? "";

export async function apiFetch<T>(
  path: string,
  init?: RequestInit,
): Promise<T> {
  let resp: Response;
  try {
    resp = await fetch(`${API_BASE}${path}`, {
      credentials: "include",
      headers: { "Content-Type": "application/json" },
      ...init,
    });
  } catch {
    throw new ApiError(0, "network_error");
  }

  if (resp.status === 204) {
    return undefined as T;
  }

  let body: unknown = null;
  const text = await resp.text();
  if (text) {
    try {
      body = JSON.parse(text);
    } catch {
      body = text;
    }
  }

  if (!resp.ok) {
    let detail = `http_${resp.status}`;
    let data: unknown;
    if (typeof body === "object" && body !== null && "detail" in body) {
      data = (body as { detail: unknown }).detail;
      detail = typeof data === "string" ? data : JSON.stringify(data);
    }
    throw new ApiError(resp.status, detail, data);
  }

  return body as T;
}
