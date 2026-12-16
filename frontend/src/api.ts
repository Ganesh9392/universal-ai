// Thin client for the Meridian API. The token lives in sessionStorage (cleared when the tab closes).
const BASE = "/api/v1";
const TOKEN_KEY = "meridian.token";

export class ApiError extends Error {
  constructor(public status: number, public code: string, message: string, public details?: unknown) {
    super(message);
  }
}

export const token = {
  get: () => sessionStorage.getItem(TOKEN_KEY),
  set: (t: string) => sessionStorage.setItem(TOKEN_KEY, t),
  clear: () => sessionStorage.removeItem(TOKEN_KEY),
};

let onUnauthorized: () => void = () => {};
export const setUnauthorizedHandler = (fn: () => void) => { onUnauthorized = fn; };

async function request<T>(method: string, path: string, body?: unknown, isForm = false): Promise<T> {
  const headers: Record<string, string> = {};
  const t = token.get();
  if (t) headers.Authorization = `Bearer ${t}`;
  if (body !== undefined && !isForm) headers["Content-Type"] = "application/json";
  const res = await fetch(BASE + path, {
    method,
    headers,
    body: body === undefined ? undefined : isForm ? (body as FormData) : JSON.stringify(body),
  });
  if (res.status === 401 && path !== "/auth/login") onUnauthorized();
  const text = await res.text();
  const data = text ? JSON.parse(text) : null;
  if (!res.ok) {
    const err = data?.error ?? {};
    throw new ApiError(res.status, err.code ?? "error", err.message ?? res.statusText, err.details);
  }
  return data as T;
}

export const api = {
  get: <T,>(p: string) => request<T>("GET", p),
  post: <T,>(p: string, b?: unknown) => request<T>("POST", p, b ?? {}),
  put: <T,>(p: string, b: unknown) => request<T>("PUT", p, b),
  patch: <T,>(p: string, b: unknown) => request<T>("PATCH", p, b),
  del: <T,>(p: string) => request<T>("DELETE", p),
  upload: <T,>(p: string, form: FormData) => request<T>("POST", p, form, true),
  async download(path: string, filename: string) {
    const res = await fetch(BASE + path, { headers: { Authorization: `Bearer ${token.get()}` } });
    if (!res.ok) throw new ApiError(res.status, "download_failed", "Download failed");
    const url = URL.createObjectURL(await res.blob());
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    a.click();
    URL.revokeObjectURL(url);
  },
};

/** Server-sent events over fetch (so the bearer token is sent as a header, never in the URL). */
export function streamTaskEvents(taskId: string, onEvent: (e: RunEvent) => void, onEnd: () => void): () => void {
  const ctrl = new AbortController();
  let last = 0;
  (async () => {
    for (let attempt = 0; attempt < 5 && !ctrl.signal.aborted; attempt++) {
      try {
        const res = await fetch(`${BASE}/tasks/${taskId}/stream?after=${last}`, {
          headers: { Authorization: `Bearer ${token.get()}` },
          signal: ctrl.signal,
        });
        if (!res.ok || !res.body) return;
        const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
        let buf = "";
        for (;;) {
          const { value, done } = await reader.read();
          if (done) break;
          buf += value;
          let idx;
          while ((idx = buf.indexOf("\n\n")) >= 0) {
            const chunk = buf.slice(0, idx);
            buf = buf.slice(idx + 2);
            const ev = /^event: (.+)$/m.exec(chunk)?.[1];
            const data = /^data: (.+)$/m.exec(chunk)?.[1];
            if (ev === "run_event" && data) {
              const e = JSON.parse(data) as RunEvent;
              last = e.id;
              onEvent(e);
            } else if (ev === "end") {
              onEnd();
              return;
            }
          }
        }
      } catch {
        if (ctrl.signal.aborted) return;
        await new Promise((r) => setTimeout(r, 1000 * (attempt + 1)));
      }
    }
  })();
  return () => ctrl.abort();
}

export interface RunEvent { id: number; task_id: string; run_id: string | null; node_id: string | null; type: string; data: Record<string, unknown>; created_at: string }
