import { useCallback, useEffect, useState } from "react";

const KEY = "regulens.apiKey";

/** Session-scoped so the key does not outlive the browser tab. */
export const apiKey = {
  get: () => sessionStorage.getItem(KEY) ?? "",
  set: (value: string) => (value ? sessionStorage.setItem(KEY, value) : sessionStorage.removeItem(KEY)),
};

export class ApiError extends Error {
  constructor(
    message: string,
    public status: number,
  ) {
    super(message);
  }
}

async function request(path: string, init: RequestInit = {}): Promise<Response> {
  const headers = new Headers(init.headers);
  if (apiKey.get()) headers.set("X-API-Key", apiKey.get());
  if (typeof init.body === "string") headers.set("Content-Type", "application/json");
  let response: Response;
  try {
    response = await fetch(`/api${path}`, { ...init, headers });
  } catch {
    throw new ApiError("The server could not be reached. Check that the backend is running.", 0);
  }
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    const detail = body?.detail;
    const message = Array.isArray(detail)
      ? detail.map((d: { msg: string }) => d.msg.replace(/^Value error, /, "")).join("; ")
      : (detail ?? `The request failed (${response.status}).`);
    throw new ApiError(response.status === 401 ? "An API key is required. Add it in Settings." : message, response.status);
  }
  return response;
}

export const api = {
  get: async <T>(path: string): Promise<T> => (await request(path)).json(),
  post: async <T>(path: string, body: unknown): Promise<T> =>
    (await request(path, { method: "POST", body: JSON.stringify(body) })).json(),
  put: async <T>(path: string, body: unknown): Promise<T> =>
    (await request(path, { method: "PUT", body: JSON.stringify(body) })).json(),
  remove: async (path: string): Promise<void> => void (await request(path, { method: "DELETE" })),
  upload: async <T>(path: string, form: FormData): Promise<T> =>
    (await request(path, { method: "POST", body: form })).json(),
  blob: async (path: string): Promise<Blob> => (await request(path)).blob(),
};

export function saveBlob(blob: Blob, name: string) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 10_000);
}

export const errorText = (e: unknown) => (e instanceof Error ? e.message : "Something went wrong.");

/** Load a GET endpoint; stale responses are ignored when the path changes. */
export function useApi<T>(path: string | null) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(path !== null);
  const [version, setVersion] = useState(0);
  useEffect(() => {
    if (path === null) return;
    let live = true;
    setLoading(true);
    setError("");
    api
      .get<T>(path)
      .then((d) => live && setData(d))
      .catch((e) => live && setError(errorText(e)))
      .finally(() => live && setLoading(false));
    return () => {
      live = false;
    };
  }, [path, version]);
  const reload = useCallback(() => setVersion((v) => v + 1), []);
  return { data, error, loading, reload };
}

export const formatDate = (value: string | null | undefined) =>
  value
    ? new Date(value.length === 10 ? `${value}T00:00:00` : value).toLocaleDateString("en-IN", {
        day: "numeric",
        month: "short",
        year: "numeric",
      })
    : "Not stated";

export const formatDateTime = (value: string) =>
  new Date(value).toLocaleString("en-IN", { day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" });

export function location(p: { page_start: number | null; page_end: number | null; clause: string | null; section: string }) {
  const parts: string[] = [];
  if (p.page_start) parts.push(p.page_end && p.page_end !== p.page_start ? `pp. ${p.page_start}–${p.page_end}` : `p. ${p.page_start}`);
  if (p.clause) parts.push(`para ${p.clause}`);
  if (p.section) parts.push(p.section);
  return parts.join(" · ");
}
