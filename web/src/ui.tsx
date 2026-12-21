import DOMPurify from "dompurify";
import { marked } from "marked";
import { type ReactNode, type RefObject, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { ApiError, type Row } from "./api";

// ---------------------------------------------------------------- data hooks

/** Name the browser tab after what is open, once it has loaded. */
let title = document.title, prefix = "";
const showTitle = () => { document.title = prefix ? `${prefix} · ${title}` : title; };
/** The page's own title. Live progress goes in front of it (titlePrefix). */
export function pageTitle(t: string) { title = t; showTitle(); }
export function titlePrefix(p: string) { prefix = p; showTitle(); }

export function useTitle(parts: (string | null | undefined)[]) {
  const cut = (x: string) => x.length <= 60 ? x : x.slice(0, 60).replace(/\s+\S*$/, "") + "…";
  const t = parts.filter(Boolean).map((x) => cut(String(x))).join(" · ");
  useEffect(() => { if (parts[0]) pageTitle(`${t} · Intelligence`); }, [t]);
}

/** Code blocks and wide tables scroll sideways, so keyboard users must be able to focus them. */
export function focusablePre(html: string): string {
  if (!html.includes("<pre") && !html.includes("<table")) return html;
  const doc = new DOMParser().parseFromString(`<div>${html}</div>`, "text/html");
  doc.querySelectorAll("pre").forEach((p) => p.setAttribute("tabindex", "0"));
  // Each cell carries its column's heading, so a phone can show a table row as a small card.
  doc.querySelectorAll("table").forEach((t) => {
    const heads = [...t.querySelectorAll("thead th")].map((h) => h.textContent?.trim() ?? "");
    t.querySelectorAll("tbody tr").forEach((tr) => [...tr.children].forEach((td, i) => heads[i] && td.setAttribute("data-label", heads[i])));
    t.classList.add("stackable");
    if (heads.length > 4) t.setAttribute("tabindex", "0");
  });
  return doc.body.firstElementChild!.innerHTML;
}

/** Older job titles were cut at a fixed length, sometimes mid-word: end them at a word with an ellipsis. */
export function tidyTitle(t: string | null | undefined): string {
  const s = (t ?? "").trim();
  if (s.length < 100 || /[.?!…)"]$/.test(s)) return s;
  return s.slice(0, s.lastIndexOf(" ")).replace(/[,;:\-]$/, "") + "…";
}

/** A job's heading: the whole first line of its request when the stored title is a shortened copy of it. */
export function jobHeading(j: { title?: string; prompt?: string }): string {
  const first = (j.prompt ?? "").trim().split("\n")[0] ?? "";
  const t = (j.title ?? "").trim();
  if (first.length > t.length && t.length >= 100 && first.startsWith(t.replace(/…$/, ""))) return first.length > 260 ? tidyTitle(first.slice(0, 260)) : first;
  return tidyTitle(t);
}

/** Agent text sometimes keeps markdown emphasis; in one-line places show it as plain words. */
export const plain = (t: string | null | undefined) => (t ?? "").replace(/\*\*([^*]+)\*\*/g, "$1").replace(/__([^_]+)__/g, "$1");

/** A statement that starts with a "[Kind of source]" tag shows the tag as a small chip. */
export function Tagged({ text }: { text: string }) {
  const m = /^\[([^\]]{2,48})\]\s*/.exec(text ?? "");
  if (!m) return <>{text}</>;
  return <><span className="tag-chip">{m[1]}</span>{text.slice(m[0].length)}</>;
}

export function useLoad<T>(fn: () => Promise<T>, deps: unknown[]): {
  data: T | undefined; error: string | undefined; reload: () => void; loading: boolean;
} {
  const [data, setData] = useState<T>();
  const [error, setError] = useState<string>();
  const [loading, setLoading] = useState(true);
  const [tick, setTick] = useState(0);
  useEffect(() => {
    let live = true;
    setLoading(true);
    fn()
      .then((d) => live && (setData(d), setError(undefined)))
      .catch((e) => live && setError(String(e.message ?? e)))
      .finally(() => live && setLoading(false));
    return () => {
      live = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, tick]);
  const reload = useCallback(() => setTick((t) => t + 1), []);
  return { data, error, reload, loading };
}

export function usePoll(reload: () => void, ms: number, active = true) {
  useEffect(() => {
    if (!active) return;
    const t = setInterval(reload, ms);
    return () => clearInterval(t);
  }, [reload, ms, active]);
}

/** Run an action, surface API errors (including gate reasons) in a toast. */
/** A textarea that grows with its text, line by line, up to its CSS max-height; then it scrolls. */
export function useAutoGrow(ref: RefObject<HTMLTextAreaElement | null>, value: string) {
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${el.scrollHeight}px`;
  }, [ref, value]);
}

export function useAction() {
  const [busy, setBusy] = useState(false);
  const run = useCallback(async <T,>(fn: () => Promise<T>, ok?: string | ((r: T) => string)): Promise<T | undefined> => {
    setBusy(true);
    try {
      const r = await fn();
      if (ok) toast(typeof ok === "string" ? ok : ok(r));
      return r;
    } catch (e) {
      const err = e as ApiError;
      toast(err.message + (err.reasons?.length ? ":\n• " + err.reasons.join("\n• ") : ""), true);
      return undefined;
    } finally {
      setBusy(false);
    }
  }, []);
  return { busy, run };
}

// ---------------------------------------------------------------- toast

type Toast = { id: number; text: string; error: boolean };
let pushToast: (t: Toast) => void = () => {};
let toastId = 0;
export function toast(text: string, error = false) {
  pushToast({ id: ++toastId, text, error });
}
export function Toasts() {
  const [items, setItems] = useState<Toast[]>([]);
  useEffect(() => {
    pushToast = (t) => {
      setItems((xs) => [...xs, t]);
      setTimeout(() => setItems((xs) => xs.filter((x) => x.id !== t.id)), t.error ? 9000 : 3500);
    };
  }, []);
  return (
    <div className="toasts">
      {items.map((t) => (
        <div key={t.id} className={`toast ${t.error ? "error" : ""}`} onClick={() =>
          setItems((xs) => xs.filter((x) => x.id !== t.id))}>{t.text}</div>
      ))}
    </div>
  );
}

// ---------------------------------------------------------------- display

export function Markdown({ text }: { text: string }) {
  const html = useMemo(() => focusablePre(DOMPurify.sanitize(marked.parse(text ?? "", { async: false }) as string))
    // The page has its own h1, so a document's title comes one level below it.
    .replace(/<h1(?=[\s>])/g, '<h2 class="doc-title"').replace(/<\/h1>/g, "</h2>"), [text]);
  return <div className="md" dangerouslySetInnerHTML={{ __html: html }} />;
}

const STATUS_TONE: Record<string, string> = {
  queued: "muted", running: "info", cancel_requested: "warn", verifying: "info", consolidating: "info",
  review_ready: "good", completed: "good", published: "good", paused: "warn", cancelled: "muted", failed: "bad",
  candidate: "info", approved: "good", rejected: "bad", deprecated: "muted", reviewed: "good",
  provisional: "warn", superseded: "muted", withdrawn: "bad", staged: "info", accepted: "good", deferred: "warn",
  supported: "good", partially_supported: "warn", unsupported: "bad", contradicted: "bad",
  source_unavailable: "warn", limited: "warn", retired: "muted", open: "info", acted: "good", dismissed: "muted",
  observed: "info", user_reported: "good", synthetic: "muted", pending: "warn", granted: "good", declined: "muted",
};

export function Badge({ children, tone }: { children: ReactNode; tone?: string }) {
  const t = tone ?? (typeof children === "string" ? STATUS_TONE[children] : undefined) ?? "muted";
  // Plain words read as sentence case ("Review ready"); tags, versions and counts keep their own case.
  const status = typeof children === "string" && /^[a-z][a-z _]*$/.test(children);
  const text = typeof children === "string" ? children.replace(/_/g, " ") : children;
  return <span className={`badge ${t}`}>{status && typeof text === "string" ? text.charAt(0).toUpperCase() + text.slice(1) : text}</span>;
}

/** Page title block shared by every section. */
export function PageHead({ title, sub, actions }: { title: ReactNode; sub?: ReactNode; actions?: ReactNode }) {
  return (
    <header className="page-head">
      <div><h1>{title}</h1>{sub && <p>{sub}</p>}</div>
      {actions && <div className="page-actions">{actions}</div>}
    </header>
  );
}

// ---------------------------------------------------------------- decisions (inbox)

const ACTION: Record<string, string> = {
  findings: "Review", maintenance: "Review", skill_candidate: "Decide", evaluation: "Decide",
  principle_candidate: "Decide", impact: "Check", reflection_suggested: "Reflect", reflection: "Decide",
  consent: "Decide", job_failed: "Open", report: "Read",
};

export function inboxLink(fallbackWs: string, i: Row): string {
  const ws = i.workspace_id ?? fallbackWs;
  const d = i.detail ?? {};
  switch (i.kind) {
    case "findings": case "maintenance": case "job_failed": return `#/${ws}/studio/${i.object_id}`;
    case "skill_candidate": case "evaluation": return `#/${ws}/skills/${d.skill_id ?? ""}`;
    case "impact": case "reflection_suggested": return `#/${ws}/skills/${i.object_id}`;
    case "reflection": return `#/${ws}/wisdom/${i.object_id}`;
    case "principle_candidate": return `#/${ws}/wisdom`;
    case "consent": return `#/${ws}/memory`;
    case "report": return d.thread_id ? `#/${ws}/ask/${d.thread_id}` : `#/${ws}/studio/${i.object_id}`;
    default: return `#/${ws}/studio`;
  }
}

export function inboxDetail(i: Row): string {
  const d = i.detail ?? {};
  if (d.verification && Object.keys(d.verification).length)
    return "Independently verified: " + Object.entries(d.verification)
      .map(([k, v]) => `${v} ${k.replace(/_/g, " ")}`).join(", ");
  if (i.kind === "findings") return "Waiting for independent verification";
  if (d.reason) return String(d.reason);
  if (d.attribution) return `Attributed to ${String(d.attribution).replace(/_/g, " ")}`;
  if (d.memory_ids?.length) return `${d.memory_ids.length} new memories from your feedback`;
  if (i.kind === "consent") return "It would stay a private memory in this workspace, never evidence";
  if (i.kind === "report") return "Research you started from a conversation; the report is in the conversation";
  return "";
}

export function DecisionRow({ item, ws, primary, onDismiss }: {
  item: Row; ws: string; primary?: boolean; onDismiss?: () => void;
}) {
  const detail = inboxDetail(item);
  return (
    <div className="decision-row">
      
      <div className="grow">
        <div className="decision-title">{item.title}</div>
        <div className="decision-sub">{detail}{detail && " · "}<When at={item.created_at} /></div>
      </div>
      {onDismiss && <button className="ghost small" onClick={onDismiss} title="Dismiss without deciding">Dismiss</button>}
      <a className={`button ${primary ? "primary" : ""}`} href={inboxLink(ws, item)}>{ACTION[item.kind] ?? "Open"}</a>
    </div>
  );
}

export function When({ at }: { at?: string | null }) {
  if (!at) return null;
  const d = new Date(at);
  return <time title={d.toLocaleString()}>{relative(d)}</time>;
}

export function relative(d: Date): string {
  const s = (Date.now() - d.getTime()) / 1000;
  if (s < 0) return "in " + relativeSpan(-s);
  if (s < 60) return "just now";
  return relativeSpan(s) + " ago";
}
function relativeSpan(s: number) {
  if (s < 3600) return `${Math.round(s / 60)} min`;
  if (s < 86400) return `${Math.round(s / 3600)} h`;
  return `${Math.round(s / 86400)} d`;
}

export function money(x: unknown) {
  const n = Number(x ?? 0);
  return `$${n.toFixed(n < 1 ? 3 : 2)}`;
}

export function Empty({ children }: { children: ReactNode }) {
  return <div className="empty">{children}</div>;
}

export function Section({ title, actions, children, level: H = "h3" }: { title: ReactNode; actions?: ReactNode; children: ReactNode; level?: "h2" | "h3" }) {
  return (
    <section className="section">
      <header><H>{title}</H>{actions && <div className="actions">{actions}</div>}</header>
      {children}
    </section>
  );
}

// ---------------------------------------------------------------- forms

/** A decision form that insists on a rationale (every decision is recorded with one). */
export function DecisionForm({ options, onSubmit, busy, extra, placeholder }: {
  options: { value: string; label: string; tone?: string }[];
  onSubmit: (decision: string, rationale: string, extra: Row) => void;
  busy?: boolean;
  extra?: { key: string; label: string; multiline?: boolean }[];
  placeholder?: string;
}) {
  const [rationale, setRationale] = useState("");
  const [vals, setVals] = useState<Row>({});
  return (
    <div className="decision">
      <textarea rows={2} placeholder={placeholder ?? "Rationale (required): why this decision?"} value={rationale}
        onChange={(e) => setRationale(e.target.value)} />
      {extra?.map((f) => f.multiline ? (
        <textarea key={f.key} rows={6} placeholder={f.label} value={vals[f.key] ?? ""}
          onChange={(e) => setVals({ ...vals, [f.key]: e.target.value })} />
      ) : (
        <input key={f.key} placeholder={f.label} value={vals[f.key] ?? ""}
          onChange={(e) => setVals({ ...vals, [f.key]: e.target.value })} />
      ))}
      <div className="row">
        {options.map((o) => (
          <button key={o.value} className={o.tone ?? ""} disabled={busy || !rationale.trim()}
            onClick={() => onSubmit(o.value, rationale, vals)}>{o.label}</button>
        ))}
      </div>
    </div>
  );
}

export function Tabs({ tabs, value, onChange }: { tabs: [string, ReactNode][]; value: string; onChange: (v: string) => void }) {
  return (
    <div className="tabs" role="tablist">
      {tabs.map(([k, label]) => (
        <button key={k} role="tab" aria-selected={k === value} className={k === value ? "active" : ""}
          onClick={() => onChange(k)}>{label}</button>
      ))}
    </div>
  );
}

export function Modal({ title, onClose, children, wide }: { title: string; onClose: () => void; children: ReactNode; wide?: boolean }) {
  const ref = useRef<HTMLDivElement>(null);
  const close = useRef(onClose);
  close.current = onClose;
  useEffect(() => {
    const before = document.activeElement as HTMLElement | null;
    if (!ref.current?.contains(before)) ref.current?.focus(); // unless a field inside asked for it
    const k = (e: KeyboardEvent) => {
      if (e.key === "Escape") return close.current();
      if (e.key !== "Tab" || !ref.current) return;
      const all = [...ref.current.querySelectorAll<HTMLElement>("a[href], button:not(:disabled), input, textarea, select, summary, [tabindex='0']")].filter((x) => x.offsetParent);
      const first = all[0], last = all[all.length - 1], at = document.activeElement;
      if (e.shiftKey && (at === first || at === ref.current)) { e.preventDefault(); last?.focus(); }
      else if (!e.shiftKey && at === last) { e.preventDefault(); first?.focus(); }
    };
    window.addEventListener("keydown", k);
    return () => { window.removeEventListener("keydown", k); before?.focus?.(); };
  }, []);
  return (
    <div className="modal-bg" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className={`modal${wide ? " wide" : ""}`} ref={ref} role="dialog" aria-modal="true" aria-label={title} tabIndex={-1}>
        <header><h3>{title}</h3><button className="ghost" aria-label="Close" onClick={onClose}>✕</button></header>
        {children}
      </div>
    </div>
  );
}

export function Json({ value }: { value: unknown }) {
  return <pre className="json">{JSON.stringify(value, null, 2)}</pre>;
}
