// Thin client for the local Intelligence API.

// eslint-disable-next-line @typescript-eslint/no-explicit-any
export type Row = Record<string, any>;

export class ApiError extends Error {
  reasons: string[];
  status: number;
  constructor(message: string, status: number, reasons: string[] = []) {
    super(message);
    this.status = status;
    this.reasons = reasons;
  }
}

async function call<T>(method: string, path: string, body?: unknown): Promise<T> {
  const res = await fetch(`/api${path}`, {
    method,
    headers: body === undefined ? {} : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const text = await res.text();
  let data: unknown = text;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    /* plain text (e.g. SKILL.md export) */
  }
  if (!res.ok) {
    const d = (data ?? {}) as Row;
    const msg = typeof d.detail === "string" ? d.detail : JSON.stringify(d.detail ?? d);
    throw new ApiError(msg || res.statusText, res.status, d.reasons ?? []);
  }
  return data as T;
}

/** POST whose answer is server-sent events: each event's JSON goes to onEvent as it arrives. Resolves when the stream
 *  ends; throws like the other calls when the request itself is refused. */
async function stream(path: string, body: unknown, onEvent: (e: Row) => void): Promise<void> {
  const res = await fetch(`/api${path}`, {
    method: "POST", headers: { "Content-Type": "application/json", Accept: "text/event-stream" }, body: JSON.stringify(body),
  });
  if (!res.ok || !res.body) {
    const d = await res.json().catch(() => ({})) as Row;
    throw new ApiError(typeof d.detail === "string" ? d.detail : res.statusText, res.status, d.reasons ?? []);
  }
  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
  let buf = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) return;
    buf += value;
    for (let i = buf.indexOf("\n\n"); i >= 0; i = buf.indexOf("\n\n")) {
      const data = buf.slice(0, i).split("\n").filter((l) => l.startsWith("data:")).map((l) => l.slice(5).trimStart()).join("\n");
      buf = buf.slice(i + 2);
      if (data) onEvent(JSON.parse(data));
    }
  }
}

export const api = {
  stream,
  get: <T = Row>(p: string) => call<T>("GET", p),
  post: <T = Row>(p: string, b: unknown = {}) => call<T>("POST", p, b),
  put: <T = Row>(p: string, b: unknown) => call<T>("PUT", p, b),
  patch: <T = Row>(p: string, b: unknown) => call<T>("PATCH", p, b),
  del: <T = Row>(p: string) => call<T>("DELETE", p),
};

export const TERMINAL = new Set(["review_ready", "completed", "published", "cancelled", "failed"]);
