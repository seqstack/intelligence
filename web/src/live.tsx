import { createContext, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import DOMPurify from "dompurify";
import { marked } from "marked";
import { api, type Row } from "./api";
import { TestMini } from "./skill/TestMini";
import { tidyTitle } from "./ui";

/** Agents running right now, kept current by one server-sent stream for the whole app. */
const LiveContext = createContext<Row[]>([]);

export function LiveProvider({ children }: { children: ReactNode }) {
  const [running, setRunning] = useState<Row[]>([]);
  useEffect(() => {
    let es: EventSource | null = null;
    let retry: ReturnType<typeof setTimeout> | undefined;
    const open = () => {
      es = new EventSource("/api/live/stream");
      es.addEventListener("live", (m) => setRunning(JSON.parse((m as MessageEvent).data)));
      es.onerror = () => {
        es?.close();
        // A short break keeps what we know; if the server is gone, nothing should still look as if it runs.
        api.get<Row[]>("/live").then(setRunning).catch(() => setRunning([]));
        retry = setTimeout(open, 4000);
      };
    };
    api.get<Row[]>("/live").then(setRunning).catch(() => undefined);
    open();
    return () => { es?.close(); clearTimeout(retry); };
  }, []);
  return <LiveContext.Provider value={running}>{children}</LiveContext.Provider>;
}

export const useLive = () => useContext(LiveContext);

/** Seconds since a timestamp, ticking once a second while mounted. */
export function useElapsed(since?: string | null): number {
  const [now, setNow] = useState(Date.now());
  useEffect(() => {
    if (!since) return;
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, [since]);
  return since ? Math.max(0, (now - new Date(since).getTime()) / 1000) : 0;
}

export function clock(s: number): string {
  s = Math.floor(s);
  const m = Math.floor(s / 60), h = Math.floor(m / 60);
  return h ? `${h}:${String(m % 60).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}` : `${m}:${String(s % 60).padStart(2, "0")}`;
}

/** What an agent is doing, as a short verb phrase. */
export function verb(j: Row): string {
  const d: string = j.live?.doing ?? "";
  if (d) return d.split(":")[0];
  return j.status === "cancel_requested" ? "stopping" : "starting";
}

// --------------------------------------------------------------------------- top bar pill

/** Shows only while an agent runs: who, what it's doing, how long. Opens a small live view. */
export function RunningPill({ ws }: { ws: string }) {
  const running = useLive();
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  const first = running[0];
  const secs = useElapsed(first?.started_at);
  useEffect(() => {
    if (!open) return;
    const close = (e: MouseEvent) => { if (!ref.current?.contains(e.target as Node)) setOpen(false); };
    const esc = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    document.addEventListener("mousedown", close);
    document.addEventListener("keydown", esc);
    return () => { document.removeEventListener("mousedown", close); document.removeEventListener("keydown", esc); };
  }, [open]);
  useEffect(() => { if (!first) setOpen(false); }, [first]);
  if (!first) return null;
  return (
    <div className="run-pill-wrap" ref={ref}>
      <button className={`run-pill${first.progress ? " counted" : ""}`} aria-expanded={open} aria-haspopup="dialog" onClick={() => setOpen(!open)}>
        <b>{first.progress?.doing ?? first.agent}</b>{first.progress ? <span className="n">{first.progress.done} of {first.progress.total}</span> : <span className="tl">{verb(first)}</span>}
        <span className="t">{clock(secs)}</span>
        {running.length > 1 && <span className="more">+{running.length - 1}</span>}
        <span className="sr-only">Show live output</span>
      </button>
      {open && (
        <div className="run-pop" role="dialog" aria-label="Running now">
          {running.map((j) => <RunMini key={j.id} j={j} ws={ws} onGo={() => setOpen(false)} />)}
          <a className="run-pop-foot" href={`#/${ws}/engine`} onClick={() => setOpen(false)}>Open the Engine room</a>
        </div>
      )}
    </div>
  );
}

function RunMini({ j, ws, onGo }: { j: Row; ws: string; onGo: () => void }) {
  const secs = useElapsed(j.started_at);
  const agent = (
    <div className="run-mini">
      <div className="run-mini-head">
        <b>{j.agent}</b><span className="muted">{verb(j)}</span>
        <span className="grow" /><span className="mono small muted">{clock(secs)}</span>
      </div>
      <a className="run-mini-title" href={`#/${j.workspace_id ?? ws}/studio/${j.id}`} onClick={onGo}>{tidyTitle(j.title)}</a>
      {j.progress && <div className="run-mini-count"><progress max={j.progress.total} value={j.progress.done} aria-label="Done so far" /><span>{j.progress.done} of {j.progress.total}</span></div>}
      {j.live?.text?.trim() && <LiveText text={j.live.text} lines={5} />}
    </div>
  );
  return j.kind === "evaluation" ? <TestMini j={j} secs={secs} time={clock(secs)} onGo={onGo} fallback={agent} /> : agent;
}

// --------------------------------------------------------------------------- live output

// Counts as punctuation, so a mark right before it still closes ("**Offer:**").
const CARET = "\u2038";
const TAIL = 1600, NOTE = 1500; // how much the server keeps of live output (runtime/live.py) and of a note (trail.py)

/** Markdown that is still being written: the start may be cut off and the end may stop inside a mark. */
export function liveHtml(text: string): string {
  let t = text;
  if (t.length >= TAIL) {
    const nl = t.indexOf("\n"); // start at a whole line if one is near, otherwise at a whole word
    t = t.slice(nl >= 0 && nl < 500 ? nl + 1 : t.indexOf(" ") + 1)
      .replace(/^([^*\n]*[^\s*])\*{1,3}(?=[\s.,;:)]|$)/, "$1"); // the end of a mark whose start was cut off
  }
  t = t.replace(/^\s*\n/, "").trimEnd();
  // No links or images: this is redrawn every second, and nothing in it should load or be clicked.
  return toHtml(finish(t, text.length >= TAIL)).replace(CARET, '<span class="caret" aria-hidden="true"></span>');
}

/** Close whatever mark the text stops in, and put the caret where it stopped. */
function finish(t: string, cut = false): string {
  const fences = t.match(/^ *```.*$/gm) ?? [];
  // A cut-off start can lie inside a code block: then the first bare fence closes it.
  const inside = cut && fences.length % 2 === 1 && fences[0]?.trim() === "```";
  if (inside) t = "```\n" + t;
  if (fences.length % 2 === 1 && !inside) t += CARET;
  else {
    const at = t.lastIndexOf("\n") + 1;
    let last = t.slice(at).replace(/\[([^\]]*)\]\([^)]*$/, "$1").replace(/(^|[\s(])(\*{1,3}|_{1,2}|`)$/, "$1");
    if (/^ *```$/.test(last)) last += `\n\n${CARET}`;
    else if (/^ *\|.*\|$/.test(last)) last = /^[\s|:-]+$/.test(last) ? last : last.slice(0, -1) + CARET + "|";
    else {
      const code = (last.match(/`/g) ?? []).length % 2 === 1;
      const prose = last.replace(/`[^`]*(`|$)/g, "").replace(/^\s*\* /, "");
      const bold = (prose.match(/\*\*/g) ?? []).length % 2 === 1;
      // "**words*" is a closing mark that has only half arrived.
      const half = bold && /[^*\s]\*$/.test(last);
      const em = !half && (prose.replace(/\*\*/g, "").match(/(?<![\s\d])\*|\*(?![\s\d])/g) ?? []).length % 2 === 1;
      last = (half ? last.slice(0, -1) : last) + CARET + (code ? "`" : "") + (em ? "*" : "") + (bold ? "**" : "");
    }
    t = t.slice(0, at) + last;
  }
  return t;
}

const TAGS = ["p", "br", "strong", "em", "del", "code", "pre", "ul", "ol", "li", "blockquote", "hr", "table", "thead", "tbody", "tr", "th", "td"];
/** What agents write, as safe HTML. Their headings become bold lines: they are not part of the page's own outline. */
function toHtml(t: string, links = false): string {
  const html = (marked.parse(t, { async: false, breaks: true }) as string)
    .replace(/<h[1-6][^>]*>/g, '<p class="lh">').replace(/<\/h[1-6]>/g, "</p>");
  return DOMPurify.sanitize(html, { ALLOWED_TAGS: links ? [...TAGS, "a"] : TAGS, ALLOWED_ATTR: links ? ["class", "start", "href"] : ["class", "start"] })
    .replace(/<a href=/g, '<a target="_blank" rel="noreferrer" href=');
}

/** A finished note by an agent. Long ones are kept only in part, and may stop in the middle of a mark. */
export function AgentNote({ text }: { text: string }) {
  const html = useMemo(() => toHtml(text.length >= NOTE ? finish(text.trimEnd()).replace(CARET, "…") : text, true), [text]);
  return <div className="agent-md" dangerouslySetInnerHTML={{ __html: html }} />;
}

/** The tail of what an agent is writing, formatted, with a caret. */
/** fill: as tall as its box (a flex column) instead of a number of lines. */
export function LiveText({ text, lines = 10, empty = "Waiting for the first words…", fill = false }:
  { text?: string; lines?: number; empty?: string; fill?: boolean }) {
  const ref = useRef<HTMLDivElement>(null);
  const html = useMemo(() => text?.trim() ? liveHtml(text) : "", [text]);
  useEffect(() => { ref.current?.scrollTo({ top: ref.current.scrollHeight }); }, [html]);
  const style = fill ? undefined : { maxHeight: `${lines * 1.6}em` };
  const cls = fill ? " fill" : "";
  return html ? <div className={`live-text agent-md${cls}`} ref={ref} tabIndex={0} role="group" aria-label="What it is writing" style={style} aria-live="off" dangerouslySetInnerHTML={{ __html: html }} />
    : <div className={`live-text${cls}`} style={style} aria-live="off"><span className="muted">{empty}</span></div>;
}
