import { useEffect, useLayoutEffect, useMemo, useRef, useState, type FormEvent } from "react";
import DOMPurify from "dompurify";
import { marked } from "marked";
import { api, ApiError, TERMINAL, type Row } from "../api";
import { ASK_EVENT, go, type PageProps } from "../App";
import { clock, LiveText, useElapsed, useLive } from "../live";
import { Empty, pageTitle, toast, useAction, useAutoGrow, useLoad, usePoll, When } from "../ui";
import { FlagForm, FlagTag } from "../challenge";
import { DeeperDialog, SkillDialog, markers, OpenAnswer, RunCard, SaveResult, savedToast, Sources, storedTalk, TALK_HINT, TalkSwitch,
  useSeenReports, useTalk } from "./conversation";

// A question typed elsewhere (Today, ⌘K, a project) is handed over here and asked: as a new conversation, or as a
// follow-up in the conversation it names.
let handoff: { q: string; thread?: string } | null = null;
export function startAsk(ws: string, q: string, thread?: string) {
  handoff = { q, thread };
  window.location.hash = `/${ws}/ask/${thread ?? "new"}`;
}

type Turn = Row;

// Claude's effort level for the next question: remembered on this device, shared by every composer.
const EFFORTS = ["low", "medium", "high", "xhigh", "max"];
const EFFORT_KEY = "ask.effort";
const EFFORT_EVENT = "ask-effort";
let serverEffort: Promise<{ configured: boolean; effort: string }> | null = null;
function askSettings() {
  serverEffort ??= api.get<Row>("/status").then((s) => ({ configured: !!s.api?.configured, effort: s.api?.default_effort ?? "low" }))
    .catch(() => ({ configured: false, effort: "low" }));
  return serverEffort;
}
function storedEffort(): string | null {
  const e = localStorage.getItem(EFFORT_KEY);
  return e && EFFORTS.includes(e) ? e : null;
}
function useEffort(): [string, (e: string) => void, boolean] {
  const [effort, setEffort] = useState(storedEffort() ?? "low");
  const [configured, setConfigured] = useState(false);
  useEffect(() => {
    askSettings().then((s) => { setConfigured(s.configured); if (!storedEffort()) setEffort(s.effort); });
    const f = () => setEffort(storedEffort() ?? "low");
    window.addEventListener(EFFORT_EVENT, f);
    return () => window.removeEventListener(EFFORT_EVENT, f);
  }, []);
  const set = (e: string) => { localStorage.setItem(EFFORT_KEY, e); setEffort(e); window.dispatchEvent(new Event(EFFORT_EVENT)); };
  return [effort, set, configured];
}
export async function currentEffort(): Promise<string> {
  return storedEffort() ?? (await askSettings()).effort;
}
const nextEffort = (e?: string) => (e && EFFORTS.indexOf(e) >= 0 ? EFFORTS[EFFORTS.indexOf(e) + 1] : undefined);

export default function Ask({ ws, id, reloadWs }: PageProps) {
  const threads = useLoad(() => api.get<Row[]>("/threads"), []);
  const threadId = id && id !== "new" ? id : undefined;
  const thread = useLoad(() => threadId ? api.get(`/threads/${threadId}`) : Promise.resolve(null), [threadId]);
  const [pending, setPending] = useState<string | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const [live, setLive] = useState<Streamed | null>(null);
  // The finished answer's job: the streamed one stays on screen until the conversation has reloaded with it.
  const [landed, setLanded] = useState<string | null>(null);
  const { run } = useAction();
  // While something an answer was missing is being researched, its box follows the research.
  // Research started from the conversation is followed until it ends, and its report appears here.
  usePoll(thread.reload, 15000, !!thread.data?.turns.some((x: Row) => x.researched && x.researched.status !== "published")
    || !!thread.data?.runs?.some((r: Row) => !TERMINAL.has(r.status)));
  const projects = useLoad(() => api.get<Row[]>("/projects"), []);

  const ask = async (q: string, tid?: string, redo?: { job: string; effort: string }) => {
    setPending(q);
    setFailed(null);
    const effort = redo?.effort ?? await currentEffort();
    const { talk, web } = storedTalk();
    setLive({ since: new Date().toISOString(), steps: [], answer_md: "", view_md: "" });
    const body = { q, thread_id: tid ?? null, effort, redo_of: redo?.job ?? null, ...(tid ? {} : { talk, web }) };
    const r = await run(async () => {
      let turn: Row | undefined;
      await api.stream("/ask/stream", body,
        (e) => {
          if (e.type === "step") setLive((l) => l && { ...l, steps: [...l.steps, e.text] });
          else if (e.type === "text") setLive((l) => l && { ...l, [e.field]: (l[e.field as "answer_md"] ?? "").slice(0, e.at) + e.delta });
          else if (e.type === "done") turn = e.turn;
          else if (e.type === "error") throw new ApiError(e.detail, 409, (e.reasons ?? []).filter((x: string) => x !== e.detail));
        }).catch((e) => {
          // A server started before streaming existed: ask the old way, all at once.
          if (e instanceof ApiError && (e.status === 404 || e.status === 405)) return api.post("/ask", body).then((x) => { turn = x; });
          throw e;
        });
      if (!turn) throw new ApiError("The connection closed before the answer finished. It may still appear in this conversation in a moment.", 0);
      return turn;
    });
    if (!r) { setPending(null); setLive(null); setFailed(q); threads.reload(); return; }
    setLanded(r.job_id);
    threads.reload();
    if (!tid) history.replaceState(null, "", `#/${ws.id}/ask/${r.thread_id}`), window.dispatchEvent(new HashChangeEvent("hashchange"));
    else thread.reload();
  };

  useEffect(() => {
    if (handoff && (handoff.thread ? id === handoff.thread : id === "new")) {
      const { q, thread } = handoff;
      handoff = null;
      ask(q, thread);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id]);

  const t = thread.data as Row | null | undefined;
  const arrived = !!landed && !!t?.turns?.some((x: Row) => x.job_id === landed);
  useEffect(() => {
    if (!landed) return;
    const clear = () => { setPending(null); setLive(null); setLanded(null); };
    if (arrived) { clear(); return; }
    const timer = setTimeout(clear, 8000); // never leave it hanging if the reload went wrong
    return () => clearTimeout(timer);
  }, [landed, arrived]);
  const showing = arrived ? null : pending;
  return (
    <div className="ask-layout">
      <ConversationList ws={ws.id} items={threads.data ?? []} current={threadId} projects={projects.data ?? []} />
      <div className="ask-main">
        {thread.error && threadId ? <NotFoundThread ws={ws.id} /> :
          t ? <Thread t={t} ws={ws.id} reloadWs={reloadWs} pending={showing} live={live} failed={failed} onAsk={(q) => ask(q, t.id)}
            onRedo={(q, job, effort) => ask(q, t.id, { job, effort })}
            onChanged={() => { thread.reload(); threads.reload(); projects.reload(); }}
            onDeleted={() => { threads.reload(); go({ section: "ask", id: undefined }); }} /> :
          threadId && !pending ? <div className="ask-loading" aria-busy="true"><span className="sr-only">Opening the conversation…</span></div> :
          (id === "new" || pending) ? <Thread t={null} ws={ws.id} reloadWs={reloadWs} pending={showing} live={live} failed={failed} onAsk={(q) => ask(q)} /> :
          <Start onAsk={(q) => { history.replaceState(null, "", `#/${ws.id}/ask/new`); ask(q); }} recent={threads.data ?? []} ws={ws.id} />}
      </div>
    </div>
  );
}

// --------------------------------------------------------------------------- list

function group(at: string): string {
  const d = new Date(at), now = new Date();
  const day = (x: Date) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const diff = (day(now) - day(d)) / 86400000;
  return diff < 1 ? "Today" : diff < 2 ? "Yesterday" : diff < 7 ? "This week" : "Earlier";
}

function ConversationList({ ws, items, current, projects }: { ws: string; items: Row[]; current?: string; projects: Row[] }) {
  const groups = useMemo(() => {
    const out: [string, Row[]][] = [];
    for (const t of items) {
      const g = group(t.updated_at);
      const last = out[out.length - 1];
      if (last && last[0] === g) last[1].push(t); else out.push([g, [t]]);
    }
    return out;
  }, [items]);
  return (
    <aside className="conv-list" aria-label="Conversations">
      <a className="button primary block new-conv" href={`#/${ws}/ask`}>
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" aria-hidden="true"><path d="M12 5v14M5 12h14" /></svg>
        New conversation</a>
      {projects.length > 0 && (
        <div className="conv-group">
          <h2 className="conv-label">Projects</h2>
          {projects.slice(0, 5).map((p) => (
            <a key={p.id} href={`#/${p.workspace_id ?? ws}/project/${p.id}`} className="conv project-link">
              <span className="conv-title">{p.title}</span>
              <span className="conv-meta">{p.notes} {Number(p.notes) === 1 ? "note" : "notes"}</span>
            </a>))}
          {projects.length > 5 && <a className="conv-more" href={`#/${ws}/project`}>All {projects.length} projects</a>}
        </div>)}
      {groups.map(([label, ts]) => (
        <div key={label} className="conv-group">
          <h2 className="conv-label">{label}</h2>
          {ts.map((t) => (
            <a key={t.id} href={`#/${ws}/ask/${t.id}`} className={`conv${t.id === current ? " on" : ""}`}
              aria-current={t.id === current ? "page" : undefined}>
              <span className="conv-title">{t.title}</span>
              <span className="conv-meta">{t.mode === "open" && "Open · "}{t.turns} {Number(t.turns) === 1 ? "question" : "questions"}{t.project_id && " · saved"}</span>
            </a>
          ))}
        </div>
      ))}
      {items.length === 0 && <p className="muted small conv-empty">Your conversations appear here. Each one keeps its questions as context for the next.</p>}
    </aside>
  );
}

// --------------------------------------------------------------------------- start

function Start({ onAsk, recent, ws }: { onAsk: (q: string) => void; recent: Row[]; ws: string }) {
  const [{ talk, web }, setTalk, setWeb] = useTalk();
  return (
    <div className="ask-start">
      <h1 className="display">{talk === "open" ? "Think it through" : "Ask your knowledge"}</h1>
      <TalkSwitch talk={talk} web={web} onTalk={setTalk} onWeb={setWeb} />
      <p className="muted lede-sm">{TALK_HINT[talk]} Follow-ups keep the conversation as context.
        {talk === "open" && " When you're done, save it or dive deeper into one question."}</p>
      <Composer onAsk={onAsk} placeholder={talk === "open" ? "What are you working on?" : "What do you want to know?"} autoFocus />
      {recent.length > 0 && (
        <div className="ask-recent">
          <h2 className="conv-label">Pick up where you left off</h2>
          {recent.slice(0, 4).map((t) => (
            <a key={t.id} className="recent-row" href={`#/${ws}/ask/${t.id}`}>
              <span className="grow">{t.title}</span>
              <span className="muted small">{t.turns} {Number(t.turns) === 1 ? "question" : "questions"} · <When at={t.updated_at} /></span>
            </a>))}
        </div>
      )}
    </div>
  );
}

function NotFoundThread({ ws }: { ws: string }) {
  return <Empty>That conversation was deleted or never existed. <a href={`#/${ws}/ask`}>Start a new one</a></Empty>;
}

// --------------------------------------------------------------------------- thread

function Thread({ t, ws, pending, live, failed, onAsk, onRedo, onDeleted, onChanged, reloadWs }:
  { t: Row | null; ws: string; reloadWs: () => void; pending: string | null; live?: Streamed | null; failed: string | null; onAsk: (q: string) => void;
    onRedo?: (q: string, job: string, effort: string) => void; onDeleted?: () => void; onChanged?: () => void }) {
  const [{ talk: newTalk, web: newWeb }, setTalk, setWeb] = useTalk();
  const talk = t?.mode ?? newTalk, web = t ? t.web : newWeb;
  const [saved, setSaved] = useState<Row | null>(null);
  const [deeper, setDeeper] = useState(false);
  const [skill, setSkill] = useState(false);
  const save = useAction(), patch = useAction();
  useSeenReports(t?.id, t?.runs);
  const doSave = async () => {
    const r = await save.run(() => api.post(`/threads/${t!.id}/save`, {}));
    if (r) { setSaved(r); savedToast(r); reloadWs(); onChanged?.(); }
  };
  const turns: Turn[] = t?.turns ?? [];
  const [hl, setHl] = useState<string | null>(null);
  const endRef = useRef<HTMLDivElement>(null);
  const seen = useRef<number | null>(turns.length || null);
  const { run } = useAction();
  // A new question or answer scrolls to its own start, so you read from the question down.
  useEffect(() => {
    if (turns.length === seen.current && !pending) return;
    const first = seen.current === null;
    seen.current = turns.length;
    if (first) return; // an opened conversation starts at its top; only new turns scroll into view
    const last = endRef.current?.parentElement?.querySelectorAll(".turn");
    // A streamed answer that lands where it is being read stays put: no jump back to its question.
    if (!pending && (last?.[last.length - 1]?.getBoundingClientRect().top ?? Infinity) < window.innerHeight) return;
    last?.[last.length - 1]?.scrollIntoView({ behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth", block: "start" });
  }, [turns.length, pending]);
  const claims = new Set(turns.flatMap((x) => x.citations.map((c: Row) => c.claim_id)));
  const last = turns[turns.length - 1];
  const wsId = t?.workspace_id ?? ws;
  const title = t?.title ?? pending ?? failed ?? "";
  useEffect(() => { pageTitle(`${title.slice(0, 60)} · Ask · Intelligence`); }, [title]);
  // Once the header has scrolled away, a slim bar under the top bar keeps Save this and Dive deeper in reach.
  const headRef = useRef<HTMLElement>(null);
  const [headGone, setHeadGone] = useState(false);
  useEffect(() => {
    const el = headRef.current;
    if (!el) return;
    const top = parseFloat(getComputedStyle(document.documentElement).getPropertyValue("--topbar")) || 60;
    const io = new IntersectionObserver(([e]) => setHeadGone(!e.isIntersecting && e.boundingClientRect.top < top),
      { rootMargin: `-${top}px 0px 0px 0px` });
    io.observe(el);
    return () => io.disconnect();
  }, [t?.id]);
  // Research sits in the conversation where it was started, not after every answer; its report opens on request.
  const runs: Row[] = t?.runs ?? [];
  const at = (s?: string) => (s ? Date.parse(s) : NaN);
  const timeline: { at: number; turn?: Turn; i?: number; run?: Row }[] = [
    ...turns.map((turn, i) => ({ at: at(turn.created_at), turn, i })),
    ...runs.map((run) => ({ at: at(run.created_at), run })),
  ].sort((a, b) => a.at - b.at);
  // The first answer written after a run finished says it drew on it.
  const usesRun = (i: number) => runs.find((r) => TERMINAL.has(r.status) && Number(r.claims) > 0
    && at(r.finished_at) < at(turns[i].created_at) && (i === 0 || at(turns[i - 1].created_at) < at(r.finished_at)));
  // At the end of the conversation, where you read: runs still going, and runs finished since the last question.
  const lastAt = at(turns[turns.length - 1]?.created_at);
  const runNotes = runs.filter((r) => !TERMINAL.has(r.status) || !(at(r.finished_at) < lastAt));
  const [openRun, setOpenRun] = useState<string | null>(null);
  const readRun = (id: string) => {
    setOpenRun(id);
    requestAnimationFrame(() => document.getElementById(`run-${id}`)?.scrollIntoView({ block: "start",
      behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" }));
  };
  // What the conversation asked for and still hasn't answered: carried from answer to answer by Claude.
  const open: Row[] = (last?.open as Row[] | null) ?? [];
  const startOpen = async (o: Row) => {
    const r = await run(() => api.post(`/threads/${t!.id}/deeper`, { prompt: o.research, mode: "auto" }), "Research started");
    if (r) { reloadWs(); onChanged?.(); }
  };
  const toOpen = () => document.getElementById("still-open")?.scrollIntoView({ block: "start",
    behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
  const actions = t && turns.length > 0 && <>
    <button className="primary" disabled={save.busy || !!pending} onClick={doSave}
      title="Keep the plan as a project, your decisions as notes, and send the facts to be checked">
      {save.busy ? "Saving…" : t.project ? "Save again" : "Save this"}</button>
    <button disabled={!!pending} onClick={() => setDeeper(true)}
      title="Agree a research question from this conversation and get a report back">Dive deeper</button>
    <button disabled={!!pending} onClick={() => setSkill(true)}
      title="Turn the procedure you worked out into a tested skill; its facts go into your encyclopedia first">Make a skill</button>
  </>;

  return (
    <div className="thread">
      {actions && <div className={`thread-bar${headGone ? " on" : ""}`} role="toolbar" aria-label="Conversation actions"
        aria-hidden={!headGone} inert={!headGone}>
        <span className="thread-bar-title">{title}</span>
        {open.length > 0 && <button className="link-button thread-bar-open" onClick={toOpen}>{open.length} still open</button>}
        {actions}
      </div>}
      <header className="thread-head" ref={headRef}>
        <div className="grow">
          <div className="thread-meta">
            {t ? <>Started <When at={t.created_at} /> · {turns.length} {turns.length === 1 ? "question" : "questions"} · {claims.size} {claims.size === 1 ? "claim" : "claims"} used</> : "New conversation"}</div>
          <h1>{title}</h1>
          <div className="thread-talk">
            {!t && !pending ? <TalkSwitch talk={talk} web={web} onTalk={setTalk} onWeb={setWeb} /> : <>
            <span className={`pill ${talk === "open" ? "info" : "muted"}`}>{talk === "open" ? "Open conversation" : "My encyclopedia"}</span>
            {talk === "open" && <TalkSwitch talk="open" web={web} disabled={!t || patch.busy}
              onWeb={(w) => t && patch.run(() => api.patch(`/threads/${t.id}`, { web: w }), w ? "Claude may search the web" : "No web searches").then(onChanged)} />}
            </>}
            {t?.project && <span className="muted small">Saved as <a href={`#/${t.project.workspace_id ?? wsId}/project/${t.project.id}`}>{t.project.title}</a>, <When at={t.project.saved_at} /></span>}
          </div>
        </div>
        {actions}
        {t && turns.length > 0 && <button className="ghost" onClick={() => copyThread(t).then(() => toast("Copied with citations"))}>Copy</button>}
        {t && onDeleted && <button className="ghost" onClick={() => {
          if (confirm("Delete this conversation? The answers stay recorded as jobs.")) run(() => api.del(`/threads/${t.id}`), "Conversation deleted").then(onDeleted);
        }}>Delete</button>}
      </header>
      {t && open.length > 0 && <StillOpen items={open} runs={runs} busy={!!pending} onResearch={startOpen} />}
      {saved && <SaveResult r={saved} onClose={() => setSaved(null)} />}
      {skill && t && <SkillDialog threadId={t.id} onClose={() => setSkill(false)} onStarted={() => { reloadWs(); onChanged?.(); }} />}
      {deeper && t && <DeeperDialog threadId={t.id} onClose={() => setDeeper(false)}
        onStarted={() => { setDeeper(false); reloadWs(); onChanged?.(); }} />}

      {timeline.map((x) => x.run
        ? <RunCard key={x.run.id} r={x.run} open={openRun === x.run.id} onToggle={(o) => setOpenRun(o ? x.run!.id : openRun === x.run!.id ? null : openRun)} />
        : <TurnView key={x.turn!.job_id} turn={x.turn!} ws={wsId} reloadWs={reloadWs} hl={hl} setHl={setHl} busy={!!pending}
          again={turns.slice(x.i! + 1).some((y) => y.question === missing(x.turn!))} onAsk={(q, at) => at === wsId ? onAsk(q) : startAsk(at, q)}
          redoneBy={turns.find((y) => y.redo_of === x.turn!.job_id)} uses={usesRun(x.i!)}
          onRedo={onRedo && ((effort) => onRedo(x.turn!.question, x.turn!.job_id, effort))} />)}
      {pending && <PendingTurn q={pending} open={talk === "open"} web={web} live={live} />}
      {!pending && runNotes.map((r) => (
        <p key={r.id} className="run-note" role="status">
          {TERMINAL.has(r.status)
            ? <><b>Research finished</b>{Number(r.claims) > 0 ? ` · ${r.claims} facts added to your knowledge` : ` · ${r.status}`} · <When at={r.finished_at} /></>
            : <><b>Research running</b> · started <When at={r.created_at} /></>}
          <span className="grow" />
          <button className="link-button" onClick={() => readRun(r.id)}>{TERMINAL.has(r.status) && r.report ? "Read the report" : "Show it"}</button>
        </p>))}
      {failed && !pending && (
        <section className="turn failed-turn">
          <h2 className="turn-q">{failed}</h2>
          <p className="muted">That question was not answered. <button className="link-button" onClick={() => onAsk(failed)}>Try again</button></p>
        </section>
      )}
      <div ref={endRef} />

      <div className="composer-dock">
        {last?.follow_ups?.length > 0 && !pending && (
          <div className="suggest">
            <span className="muted small">Ask next</span>
            {last.follow_ups.map((q: string) => <button key={q} className="chip-btn" onClick={() => onAsk(q)}>{q}</button>)}
          </div>
        )}
        <Composer onAsk={onAsk} busy={!!pending} placeholder={turns.length ? "Ask a follow-up…" : "Ask a question…"} minLength={turns.length ? 1 : 3}
          note={turns.length ? `Keeps ${turns.length} ${turns.length === 1 ? "question" : "questions"} as context` : undefined} />
      </div>
    </div>
  );
}

/** An answer on its way, as the server streams it: what it is doing, then the text as Claude writes it. */
export type Streamed = { since: string; steps: string[]; answer_md: string; view_md: string };

/** Streamed text, readable before it is finished: refs are only resolved when the answer is done, so drop them. */
export function streamHtml(md: string): string {
  return DOMPurify.sanitize(marked.parse(streamText(md), { async: false }) as string);
}

/** Streamed markdown without its refs, including one still being written. */
export function streamText(md: string): string {
  return md.replace(/\s*\[(?:c[0-9a-f]{8}|o[0-9a-f]{8}|p[0-9a-f]{8,9}|w\d{1,3})(?:\s*[,;]\s*(?:c[0-9a-f]{8}|o[0-9a-f]{8}|w\d{1,3}))*\]?/g, "")
    .replace(/\s*\[(?:[copw][0-9a-f]{0,8})?$/, ""); // a marker still being written
}

function PendingTurn({ q, open, web, live }: { q: string; open?: boolean; web?: boolean; live?: Streamed | null }) {
  const agent = useLive().find((j) => j.kind === "ask");
  const secs = useElapsed(live?.since ?? agent?.started_at);
  const steps = live?.steps ?? [];
  const writing = !!(live?.answer_md || live?.view_md);
  const html = useMemo(() => live?.answer_md ? streamHtml(live.answer_md) : "", [live?.answer_md]);
  const viewHtml = useMemo(() => live?.view_md ? streamHtml(live.view_md) : "", [live?.view_md]);
  // Follow the text as it is written, until you scroll up to read; scrolling back down to it follows again.
  const end = useRef<HTMLDivElement>(null), held = useRef(false);
  const limit = () => (document.querySelector(".composer-dock")?.getBoundingClientRect().top ?? window.innerHeight) - 16;
  useEffect(() => {
    let y = window.scrollY;
    const f = () => {
      if (window.scrollY < y - 2) held.current = true;
      else if ((end.current?.getBoundingClientRect().bottom ?? 0) <= limit() + 40) held.current = false;
      y = window.scrollY;
    };
    window.addEventListener("scroll", f, { passive: true });
    return () => window.removeEventListener("scroll", f);
  }, []);
  useEffect(() => {
    const below = (end.current?.getBoundingClientRect().bottom ?? 0) - limit();
    if (!held.current && below > 0) window.scrollBy(0, below);
  }, [html, viewHtml]);
  const doing = writing ? "Writing the answer" : steps.length ? steps[steps.length - 1]
    : open ? web ? "Thinking, and searching the web where it helps" : "Thinking it through" : "Reading your reviewed knowledge";
  return (
    <section className={`turn pending${open ? " open-turn" : ""}`} aria-busy="true">
      <h2 className="turn-q">{q}</h2>
      <div className="turn-pill"><span className="pill info"><span className="pulse" />{doing}</span>
        {secs >= 1 && <span className="muted small tabular">{clock(secs)}</span>}</div>
      {steps.length > 0 && !writing && (
        <ol className="ask-steps" aria-label="What it is doing">
          {steps.map((s, i) => <li key={i} className={i === steps.length - 1 ? "now" : "done"}>{s}</li>)}
        </ol>)}
      {steps.length > 0 && writing && (
        <details className="ask-steps-done"><summary>{steps.join(" · ")}</summary>
          <ol className="ask-steps">{steps.map((s, i) => <li key={i} className="done">{s}</li>)}</ol></details>)}
      {html ? <div className="md open-answer streaming" aria-live="off" dangerouslySetInnerHTML={{ __html: html }} />
        : !writing && (agent?.live?.text ? <LiveText text={agent.live.text} lines={6} /> : <div className="skeleton"><span /><span /><span /></div>)}
      {viewHtml && (
        <aside className="claude-view streaming"><span className="gap-kicker">Claude's view, not from your knowledge</span>
          <div className="md" dangerouslySetInnerHTML={{ __html: viewHtml }} /></aside>)}
      <div ref={end} />
    </section>
  );
}

const VERDICT: Record<string, [string, string]> = {
  yes: ["good", "From reviewed knowledge"], partly: ["warn", "Partly in your knowledge"], no: ["muted", "Not in your knowledge yet"],
};

// A question about what is current: the age of its evidence matters.
const NOWISH = /\b(current(ly)?|now(adays)?|today|latest|recent(ly)?|new(er|est)?|emerging|up[- ]and[- ]coming|state[- ]of[- ]the[- ]art|modern|as of 20\d\d|this year|gained)\b/i;

/** For a question about what is current: the years of the cited claims, when most are more than five years old. */
export function oldEvidence(question: string, citations: Row[], now = new Date().getFullYear()): string | null {
  if (!NOWISH.test(question)) return null;
  const years = citations.map((c: Row) => Math.max(0, ...[...String(c.statement ?? "").matchAll(/\b(19[5-9]\d|20\d\d)\b/g)]
    .map((m) => +m[1]).filter((y) => y <= now + 1))).filter((y) => y > 0);
  const old = years.filter((y) => y < now - 5);
  if (years.length < 3 || old.length * 2 <= years.length) return null;
  const lo = Math.min(...old), hi = Math.max(...old);
  return `Most evidence ${lo === hi ? lo : `${lo}–${hi}`}`;
}

/** start: the sentence opens a new paragraph ("p"), a list item ("li") or is a subheading ("h"). */
type Sentence = { html: string; cites: number[]; start?: "p" | "li" | "h"; inLi?: boolean };

const LIST_ITEM = /^\s*(?:[-*•]|\d+\.)\s+/;
/** A markdown heading, or a paragraph that is bold from end to end (how answers often mark a stage or step). */
const HEADING = /^\s*(?:#{1,6}\s+(.+?)\s*#*|\*\*([^*\n]+?)\*\*:?|__([^_\n]+?)__:?)\s*$/;

/** True while a piece leaves bold, italics or code open, so a sentence split there would break the markup. */
const unbalanced = (t: string) => {
  const ticks = (t.match(/`/g) ?? []).length;
  const plain = t.replace(/`[^`]*`/g, "");
  return ticks % 2 === 1 || (plain.match(/\*\*/g) ?? []).length % 2 === 1 || (plain.match(/__/g) ?? []).length % 2 === 1
    || (plain.replace(/\*\*/g, "").match(/\*/g) ?? []).length % 2 === 1;
};

/** Split into sentences, but rejoin any split that falls inside bold, italics or code. */
function splitSentences(flat: string): string[] {
  const out: string[] = [];
  let cur = "";
  for (const piece of flat.split(/(?<=[.!?][*_]*)\s+(?=[A-Z0-9“"(*_`])/)) {
    cur = cur ? `${cur} ${piece}` : piece;
    if (!unbalanced(cur)) { out.push(cur); cur = ""; }
  }
  if (cur) out.push(cur);
  return out;
}

function sentences(md: string): Sentence[] {
  const out: Sentence[] = [];
  // Paragraphs and list items keep their breaks; inside each, sentences are split so each can carry its citations.
  const blocks = md.replace(/\r/g, "").split(/\n\s*\n|\n(?=\s*(?:[-*•]|\d+\.)\s)/);
  blocks.forEach((b) => {
    const head = HEADING.exec(b);
    if (head && !/\[\d{1,3}\]/.test(b)) {
      const text = (head[1] ?? head[2] ?? head[3]).trim();
      out.push({ html: DOMPurify.sanitize(marked.parseInline(text, { async: false }) as string), cites: [], start: "h" });
      return;
    }
    const li = LIST_ITEM.test(b);
    const flat = b.replace(LIST_ITEM, "").replace(/\s+/g, " ").trim();
    if (!flat) return;
    splitSentences(flat).forEach((p, k) => {
      const cites = [...p.matchAll(/\[(\d{1,3})\]/g)].map((m) => Number(m[1]));
      const text = p.replace(/\s*\[(\d{1,3})\]/g, "");
      const start = k > 0 ? undefined : li ? "li" : out.length ? "p" : undefined;
      out.push({ html: DOMPurify.sanitize(marked.parseInline(text, { async: false }) as string), cites: [...new Set(cites)], start, inLi: li });
    });
  });
  return out;
}

/** How much room the notes beside an answer take: in full, one line each, or one line each with the last ones folded
 *  into a row of numbers (``from``: the first folded note's number). ``gapBelow``: what is missing moved from the
 *  margin to under the answer. */
type Density = { mode: "full" | "compact" | "fold"; from: number; gapBelow?: boolean };
const FULL: Density = { mode: "full", from: Infinity };
const OVERRUN = 24; // px the notes may run past the answer before they shrink
const CHIPS_H = 44; // px kept free at the end of the answer for the row of folded numbers

/** The citation marker last clicked: the open note sits level with its sentence. */
let clickedCite: HTMLElement | null = null;

/** Where a sentence starts, from the top of ``el``: the first line of the sentence before a citation marker. */
function sentenceTop(el: HTMLElement, cite: HTMLElement): number {
  const sent = cite.parentElement?.querySelector<HTMLElement>(".sent");
  const r = (sent?.getClientRects()[0] ?? cite.getBoundingClientRect());
  return r.top - el.getBoundingClientRect().top;
}

/**
 * Margin notes the way a printed book sets them: each note starts level with its passage and only
 * moves down when the note above it is still in the way, so passages keep their normal spacing.
 * An open note is the exception: it sits level with the sentence that cites it, and the notes above
 * it move up out of its way. Wide screens only; on narrow ones the notes follow their passage in the flow.
 */
function useSidenotes(ref: { current: HTMLElement | null }, dense: Density, setDense: (d: Density) => void) {
  const width = useRef(0);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const wide = window.matchMedia("(min-width: 901px)");
    const lay = () => {
      const margins = [...el.querySelectorAll<HTMLElement>(".row-line > .margin")];
      const tops = margins.map((m) => (m.parentElement as HTMLElement).offsetTop + m.offsetTop);
      const hs = margins.map((m) => m.offsetHeight);
      const lastRow = margins.length ? (margins[margins.length - 1].parentElement as HTMLElement) : null;
      // A new width sets the notes out in full again, and they shrink from there if they still don't fit.
      const w = el.clientWidth;
      const resized = width.current > 0 && Math.abs(w - width.current) > 1;
      width.current = w;
      if (!wide.matches || resized) {
        if (dense.mode !== "full" || dense.gapBelow) setDense(FULL);
      }
      if (!wide.matches) {
        margins.forEach((m) => { m.style.translate = ""; });
        el.style.setProperty("--tail", "0px");
        return;
      }
      // The open note, and where its sentence starts.
      const card = el.querySelector<HTMLElement>(".row-line > .margin .note-card.on");
      const a = card ? margins.findIndex((m) => m.contains(card)) : -1;
      let want: number | null = null;
      if (card && a >= 0) {
        const cite = clickedCite && el.contains(clickedCite) && clickedCite.classList.contains("on") ? clickedCite
          : el.querySelector<HTMLElement>(".cite-n.on");
        if (cite) {
          const inside = card.getBoundingClientRect().top - margins[a].getBoundingClientRect().top;
          want = Math.max(0, sentenceTop(el, cite) - inside - 2);
        }
      }
      const at: number[] = [];
      let bottom = -Infinity;
      margins.forEach((_, i) => {
        at[i] = i === a && want !== null ? want : Math.max(tops[i], bottom + 12);
        bottom = at[i] + hs[i];
      });
      // Notes above the open one make way for it.
      if (a > 0 && want !== null) {
        let limit = at[a] - 12;
        for (let i = a - 1; i >= 0 && at[i] + hs[i] > limit; i--) {
          at[i] = limit - hs[i];
          limit = at[i] - 12;
        }
      }
      margins.forEach((m, i) => {
        const shift = `0 ${Math.round(at[i] - tops[i])}px`;
        if (m.style.translate !== shift) m.style.translate = shift;
      });
      const end = Math.max(-Infinity, ...at.map((x, i) => x + hs[i]));
      const rowsEnd = lastRow ? lastRow.offsetTop + lastRow.offsetHeight : 0;
      const tail = `${Math.max(0, Math.round(end - rowsEnd))}px`;
      if (el.style.getPropertyValue("--tail") !== tail) el.style.setProperty("--tail", tail);
      // Notes that run past the answer get smaller: first one line each, then the last ones fold into a row of
      // numbers. Never while a note is open (it is meant to be big), and never back up until the width changes.
      if (a >= 0 || resized || end - rowsEnd <= OVERRUN) return;
      // What is missing moves under the answer before any note gets smaller.
      if (!dense.gapBelow && el.querySelector(".row-line > .margin .gap-note")) setDense({ ...dense, gapBelow: true });
      else if (dense.mode === "full") setDense({ ...dense, mode: "compact" });
      else if (dense.mode === "compact") {
        const room = rowsEnd - CHIPS_H;
        let from = Infinity;
        margins.forEach((m, i) => m.querySelectorAll<HTMLElement>(".note-card[data-num]").forEach((card) => {
          if (from === Infinity && at[i] + card.offsetTop + card.offsetHeight > room) from = Number(card.dataset.num);
        }));
        if (from !== Infinity) setDense({ ...dense, mode: "fold", from });
      }
    };
    lay();
    const ro = new ResizeObserver(lay);
    el.querySelectorAll(".row-line, .row-line > .margin").forEach((x) => ro.observe(x));
    wide.addEventListener("change", lay);
    return () => { ro.disconnect(); wide.removeEventListener("change", lay); };
  });
}

/** Bring the open note into view once it has moved, scrolling no more than needed. */
function useShowOpenNote(ref: { current: HTMLElement | null }, hl: string | null) {
  useEffect(() => {
    if (!hl) return;
    // After the margin has moved (its transition is .28 s), so the note is measured where it ends up.
    const id = window.setTimeout(() => {
      const card = ref.current?.querySelector<HTMLElement>(".note-card.on");
      if (!card) return;
      const r = card.getBoundingClientRect();
      const top = (document.querySelector(".topbar")?.getBoundingClientRect().bottom ?? 0) + 12;
      const dock = document.querySelector(".composer-dock")?.getBoundingClientRect().top ?? window.innerHeight;
      const bottom = Math.min(window.innerHeight, dock) - 12;
      const still = matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth";
      if (r.bottom > bottom) window.scrollBy({ top: Math.min(r.bottom - bottom, r.top - top), behavior: still });
      else if (r.top < top) window.scrollBy({ top: r.top - top, behavior: still });
    }, 320);
    return () => clearTimeout(id);
  }, [hl, ref]);
}

/** A passage's sentences as blocks: paragraphs, list items (a continued item keeps its indent) and subheadings. */
type Block = { kind: "p" | "li" | "lic" | "h"; items: Sentence[] };
function blocks(g: Sentence[]): Block[] {
  const out: Block[] = [];
  for (const x of g) {
    if (x.start || !out.length) {
      const kind = x.start === "h" ? "h" : x.start === "li" ? "li" : x.start === "p" ? "p" : x.inLi ? "lic" : "p";
      out.push({ kind, items: [x] });
    } else out[out.length - 1].items.push(x);
  }
  return out;
}

/** Sentences grouped into passages: a passage runs until a sentence that cites a claim, whose note sits beside it. */
function passages(ss: Sentence[]): Sentence[][] {
  const out: Sentence[][] = [];
  let cur: Sentence[] = [];
  for (const x of ss) {
    cur.push(x);
    if (x.cites.length) { out.push(cur); cur = []; }
  }
  if (cur.length) {
    if (out.length) out[out.length - 1].push(...cur); else out.push(cur);
  }
  return out;
}

/** What an answer was missing, as a question to ask: without the instructions to the researcher that may follow it. */
const missing = (turn: Turn): string => /^.*\?/s.exec(turn.research_prompt ?? "")?.[0] ?? (turn.research_prompt || turn.question);

/** The research into what the answer was missing: under way, waiting to be reviewed, or in your knowledge by now. */
function Researched({ r, again, busy, onAsk, onResearch }: { r: Row; again: boolean; busy: boolean; onAsk: () => void; onResearch: () => void }) {
  const done = r.status === "published", found = Number(r.claims), n = `${found} ${found === 1 ? "claim" : "claims"}`;
  const open = (label: string) => <a href={`#/${r.workspace_id}/studio/${r.id}`}>{label}</a>;
  const what = r.same ? "this" : "a very similar question";
  const [head, text] = done ? found
      ? ["In your knowledge now", <>You have researched {what} since. It added {n} that this answer does not use.{again && " You asked again below."}</>]
      : ["Researched, nothing confirmed", <>You have researched {what} since, but no finding held up.</>]
    : r.status === "review_ready" ? ["Researched, not in your knowledge yet", <>You have researched {what} since. The findings still have to be checked or reviewed.</>]
    : ["Being researched", <>You started research on {what} <When at={r.created_at} />.</>];
  return (
    <div className={`gap-note${done && found ? " filled" : ""}`}>
      <span className="gap-kicker">{head}</span>
      <span>{text}</span>
      <div className="gap-do">
        {done && found > 0 && !again && <button className="primary small" disabled={busy} onClick={onAsk}>Ask again</button>}
        {open(done ? "Open the research" : r.status === "review_ready" ? "Open the findings" : "Watch it")}
        {!r.same && <button className="link-button" disabled={busy} onClick={onResearch}>Research this one too</button>}
      </div>
    </div>
  );
}

/** The parts of the conversation's questions nothing has answered yet, each a click from research. */
function StillOpen({ items, runs, busy, onResearch }: { items: Row[]; runs: Row[]; busy: boolean; onResearch: (o: Row) => void }) {
  const [started, setStarted] = useState<Record<string, boolean>>({});
  return (
    <section className="still-open" id="still-open" aria-label="Still open">
      <span className="gap-kicker">Still open</span>
      <ul>{items.map((o) => {
        const going = started[o.what] || runs.some((r) => r.prompt === o.research && !TERMINAL.has(r.status));
        return (
          <li key={o.what}>
            <span className="still-what" title={o.research}>{o.what}</span>
            {going ? <span className="muted small">Being researched</span>
              : <button className="small" disabled={busy} onClick={() => { setStarted({ ...started, [o.what]: true }); onResearch(o); }}>Research this</button>}
          </li>);
      })}</ul>
    </section>
  );
}

function TurnView({ turn, ws, hl, setHl, reloadWs, again, onAsk, onRedo, redoneBy, uses, busy: asking }: { turn: Turn; ws: string; reloadWs: () => void; hl: string | null; setHl: (x: string | null) => void;
  again: boolean; onAsk: (q: string, ws: string) => void; onRedo?: (effort: string) => void; redoneBy?: Turn; uses?: Row; busy: boolean }) {
  const higher = nextEffort(turn.effort);
  const [tone, label] = VERDICT[turn.answerable] ?? VERDICT.no;
  const byN: Record<number, Row> = Object.fromEntries(turn.citations.map((c: Row) => [c.n, c]));
  const rows = useMemo(() => sentences(turn.answer_md), [turn.answer_md]);
  // Number citations in the order the answer first uses them, so they read 1, 2, 3 down the page.
  const num: Record<number, number> = {};
  rows.forEach((r) => r.cites.forEach((n) => { if (byN[n] && !num[n]) num[n] = Object.keys(num).length + 1; }));
  const { run, busy } = useAction();
  const ref = useRef<HTMLElement>(null);
  const [dense, setDense] = useState<Density>(FULL);
  useSidenotes(ref, dense, setDense);
  const mine = turn.citations.some((c: Row) => c.claim_id === hl);
  useShowOpenNote(ref, mine ? hl : null);
  useEffect(() => {
    if (!mine) return;
    const k = (e: KeyboardEvent) => { if (e.key === "Escape" && !e.defaultPrevented) setHl(null); };
    window.addEventListener("keydown", k);
    return () => window.removeEventListener("keydown", k);
  }, [mine, setHl]);
  const research = async () => {
    const q = turn.research_prompt || turn.question;
    const r = await run(() => api.post("/research", { prompt: q, mode: "auto" }), "Research started");
    if (r) { reloadWs(); go({ ws: r.workspace_id, section: "studio", id: r.id }); }
    else window.location.hash = `/${ws}/studio/new?q=${encodeURIComponent(q)}`;
  };
  const gap = turn.answerable !== "yes";
  const aged = oldEvidence(`${turn.question} ${turn.read_as ?? ""}`, turn.citations);
  if (turn.talk === "open") return <OpenTurn turn={turn} ws={ws} onRedo={onRedo} redoneBy={redoneBy} asking={asking} research={research} busy={busy} />;
  const groups = passages(rows);
  const shown = new Set<number>();
  const folded = dense.mode === "fold"
    ? turn.citations.filter((c: Row) => (num[c.n] ?? c.n) >= dense.from).sort((x: Row, y: Row) => (num[x.n] ?? x.n) - (num[y.n] ?? y.n))
    : [];
  const pick = (c: Row) => { clickedCite = null; setHl(c.claim_id === hl ? null : c.claim_id); };
  const r = turn.researched as Row | null;
  const gapNote = r ? <Researched r={r} again={again} busy={busy || asking} onResearch={research} onAsk={() => onAsk(missing(turn), r.workspace_id)} /> : (
    <div className="gap-note">
      <span className="gap-kicker">Not in your knowledge yet</span>
      {turn.missing?.length > 0 && <ul className="gap-missing">{turn.missing.map((m: string) => <li key={m}>{m}</li>)}</ul>}
      <span>{turn.research_prompt || "Research could fill this in."}</span>
      <button className="primary small" disabled={busy} onClick={research}>{busy ? "Starting…" : "Research this"}</button>
    </div>
  );
  return (
    <section className={`turn${dense.mode !== "full" ? " dense" : ""}`} data-density={dense.mode} aria-label={turn.question} ref={ref}>
      <div className="turn-grid">
        <div>
          <h2 className="turn-q">{turn.question}</h2>
          {turn.read_as && turn.read_as.toLowerCase() !== turn.question.toLowerCase() &&
            <p className="read-as">Read as: <i>{turn.read_as}</i></p>}
          <div className="turn-pill"><span className={`pill ${tone}`}>{label}</span>
            {aged && <span className="pill warn" title={`You asked what is current; most dated claims cited here are more than five years old.`}>{aged}</span>}
            <span className="muted small">{turn.citations.length} {turn.citations.length === 1 ? "claim" : "claims"} cited of {turn.claims_considered} considered
              {turn.pages_read > 0 && ` on ${turn.pages_read} ${turn.pages_read === 1 ? "page" : "pages"}`}
              {turn.carried > 0 && ` · ${turn.carried} carried from earlier questions`}
              {turn.explored?.length > 0 && ` · then ${turn.explored.join("; ")}`}
              {turn.effort && ` · effort ${turn.effort}`}
              {turn.redo_of && " · asked again"}
              {uses && <> · <a href={`#run-${uses.id}`} onClick={(e) => { e.preventDefault(); document.getElementById(`run-${uses.id}`)?.scrollIntoView({ block: "start" }); }}>
                uses the research from <When at={uses.created_at} /></a></>}</span></div>
        </div>
        <div className="margin-head" aria-hidden="true">{turn.citations.length ? "The claims behind it" : gap && !dense.gapBelow ? r ? "What was missing" : "What is missing" : ""}</div>
      </div>
      {groups.map((g, i) => {
        const cites = [...new Set(g.flatMap((x) => x.cites))].filter((n) => byN[n]);
        const fresh = cites.filter((n) => !shown.has(n));
        fresh.forEach((n) => shown.add(n));
        const notes = fresh.map((n) => byN[n]);
        const on = cites.some((n) => byN[n].claim_id === hl);
        const lastGroup = i === groups.length - 1;
        return (
          <div key={i} className="turn-grid row-line">
            <p className="answer-line">{blocks(g).map((blk, j) => (
              <span key={j} className={`blk ${blk.kind}`}>
                {blk.kind === "li" && <span className="li-dot" aria-hidden="true">•</span>}
                {blk.items.map((x, k) => (
                  <span key={k}>
                    <span className={`sent${x.start === "h" ? " sub-h" : ""}${on && x.cites.some((n) => byN[n]?.claim_id === hl) ? " on" : ""}`}
                      dangerouslySetInnerHTML={{ __html: turn.notes_used?.length ? markers(x.html, turn, ws, false) : x.html }} />
                    {x.cites.filter((n) => byN[n]).map((n) => (
                      <button key={n} className={`cite-n${byN[n].claim_id === hl ? " on" : ""}${byN[n].flag ? " flagged" : ""}`}
                        aria-label={`Claim ${num[n] ?? n}: ${byN[n].statement}`} aria-pressed={byN[n].claim_id === hl}
                        onClick={(e) => { clickedCite = e.currentTarget; setHl(byN[n].claim_id === hl ? null : byN[n].claim_id); }}>{num[n] ?? n}</button>))}
                    {" "}</span>))}
              </span>))}
            </p>
            <div className="margin">
              {notes.map((c) => {
                const n = num[c.n] ?? c.n, on = c.claim_id === hl;
                return n >= dense.from && !on ? null
                  : <MarginNote key={c.n} c={c} num={n} ws={ws} on={on} compact={dense.mode !== "full"} onPick={() => pick(c)} />;
              })}
              {lastGroup && folded.length > 0 && (
                <div className="note-fold" role="group" aria-label="More claims behind the answer">
                  <span>{folded.length === turn.citations.length ? "Claims" : "More claims"}</span>
                  {folded.map((c: Row) => (
                    <button key={c.n} className={`note-n${c.claim_id === hl ? " on" : ""}`} aria-pressed={c.claim_id === hl}
                      title={c.statement} aria-label={`Claim ${num[c.n] ?? c.n}: ${c.statement}`} onClick={() => pick(c)}>{num[c.n] ?? c.n}</button>))}
                </div>)}
              {gap && lastGroup && !dense.gapBelow && gapNote}
            </div>
          </div>
        );
      })}
      {gap && dense.gapBelow && <div className="gap-below">{gapNote}</div>}
      {turn.notes_used?.length > 0 && <Sources turn={turn} ws={ws} claims={false} />}
      {turn.view_md && <ClaudesView md={turn.view_md} />}
      {turn.challenge?.claims?.length > 0 && <Challenged c={turn.challenge} />}
      <div className="turn-actions">
        {turn.pages?.length > 0
          ? <span className="read-more">Read more: {turn.pages.map((p: Row, i: number) => <span key={p.id}>{i > 0 && " · "}
              <a href={`#/${p.workspace_id}/wiki/${p.id}`}>{p.title}</a></span>)}</span>
          : turn.topic && <a href={`#/${ws}/wiki/${turn.topic.id}`}>Open the page: {turn.topic.title}</a>}
        {onRedo && higher && !redoneBy && <button className="link-button" disabled={asking}
          title={`Answer this question again with Claude at ${higher} effort: it thinks longer and may read more pages. Slower and costs more.`}
          onClick={() => onRedo(higher)}>Ask again at {higher} effort</button>}
        {redoneBy && <span className="muted small">Asked again at {redoneBy.effort} effort below</span>}
        {!gap && (r?.same ? <a href={`#/${r.workspace_id}/studio/${r.id}`}>Open the further research</a> : <button className="link-button" disabled={busy} onClick={research}>Research further</button>)}
        <span className="grow" /><span className="muted small"><When at={turn.created_at} />
          {turn.cost_usd != null && <span title="What this answer cost on the Claude API"> · {cents(turn.cost_usd)}</span>}</span>
      </div>
    </section>
  );
}

/** An answer from an open conversation: the whole answer as written, each part marked by where it came from. */
function OpenTurn({ turn, ws, onRedo, redoneBy, asking, research, busy }: { turn: Turn; ws: string; onRedo?: (effort: string) => void;
  redoneBy?: Turn; asking: boolean; research: () => void; busy: boolean }) {
  const higher = nextEffort(turn.effort);
  const n = (k: number, one: string, many: string) => `${k} ${k === 1 ? one : many}`;
  const bits = [turn.citations.length ? n(turn.citations.length, "checked claim", "checked claims") : "nothing from your encyclopedia", turn.web_sources?.length ? n(turn.web_sources.length, "web page", "web pages") : null,
    turn.notes_used?.length ? n(turn.notes_used.length, "of your notes", "of your notes") : null].filter(Boolean);
  return (
    <section className="turn open-turn" aria-label={turn.question}>
      <h2 className="turn-q">{turn.question}</h2>
      {turn.read_as && turn.read_as.toLowerCase() !== turn.question.toLowerCase() && <p className="read-as">Read as: <i>{turn.read_as}</i></p>}
      <div className="turn-pill"><span className="pill info">Open conversation</span>
        <span className="muted small">{bits.join(" · ")}{turn.searches > 0 && ` · ${n(turn.searches, "search", "searches")}`}
          {turn.effort && ` · effort ${turn.effort}`}{turn.redo_of && " · asked again"}</span></div>
      <OpenAnswer turn={turn} ws={ws} />
      <p className="unchecked-note">Text without a marker is Claude's own knowledge and judgement. Nobody has checked it.</p>
      <Sources turn={turn} ws={ws} />
      {turn.challenge?.claims?.length > 0 && <Challenged c={turn.challenge} />}
      <div className="turn-actions">
        {turn.pages?.length > 0 && <span className="read-more">Read more: {turn.pages.map((p: Row, i: number) => <span key={p.id}>{i > 0 && " · "}
          <a href={`#/${p.workspace_id}/wiki/${p.id}`}>{p.title}</a></span>)}</span>}
        {onRedo && higher && !redoneBy && <button className="link-button" disabled={asking} onClick={() => onRedo(higher)}
          title={`Answer this question again with Claude at ${higher} effort. Slower and costs more.`}>Ask again at {higher} effort</button>}
        {redoneBy && <span className="muted small">Asked again at {redoneBy.effort} effort below</span>}
        {turn.research_prompt && <button className="link-button" disabled={busy} title={turn.research_prompt} onClick={research}>Research this</button>}
        <span className="grow" /><span className="muted small"><When at={turn.created_at} />
          {turn.cost_usd != null && <span title="What this answer cost on the Claude API, searches included"> · {cents(turn.cost_usd)}</span>}</span>
      </div>
    </section>
  );
}

export const cents = (usd: number) => usd < 0.01 ? "<1¢" : usd < 1 ? `${Math.round(usd * 100)}¢` : `$${usd.toFixed(2)}`;

/** Claude's own judgement, kept apart from the cited facts: it may suggest, but it adds no knowledge. */
function ClaudesView({ md }: { md: string }) {
  const html = useMemo(() => DOMPurify.sanitize(marked.parse(md, { async: false }) as string), [md]);
  return (
    <aside className="claude-view" aria-label="Claude's view">
      <span className="gap-kicker">Claude's view, not from your knowledge</span>
      <div className="md" dangerouslySetInnerHTML={{ __html: html }} />
    </aside>
  );
}

/** Claims the question disputes: each can be marked and sent for a recheck. */
function Challenged({ c }: { c: Row }) {
  const [open, setOpen] = useState<string | null>(null);
  const [done, setDone] = useState<Record<string, Row>>({});
  return (
    <aside className="challenged" aria-label="Claims you disputed">
      <span className="gap-kicker">You disputed {c.claims.length === 1 ? "a claim" : `${c.claims.length} claims`}</span>
      {c.summary && <p className="muted small">{c.summary}</p>}
      {c.claims.map((x: Row) => (
        <div key={x.claim_id} className="challenged-claim">
          <p>“{x.statement}”</p>
          {done[x.claim_id] ? <FlagTag flag={done[x.claim_id]} />
            : open === x.claim_id ? <FlagForm claimId={x.claim_id} quote={x.statement} compact
                onDone={(f) => { setDone({ ...done, [x.claim_id]: f }); setOpen(null); toast("Claim marked"); }} />
            : <div className="gap-do"><button className="small" onClick={() => setOpen(x.claim_id)}>Mark this claim</button>
                <a href={`#/${x.workspace_id}/knowledge/${x.claim_id}`}>How we know</a></div>}
        </div>
      ))}
    </aside>
  );
}

/** Sources behind a claim, loaded when its note is opened and kept for the session. */
const claimSources = new Map<string, Row[]>();
function useClaimSources(claimId: string, on: boolean): Row[] | null {
  const [list, setList] = useState<Row[] | null>(claimSources.get(claimId) ?? null);
  useEffect(() => {
    if (!on || claimSources.has(claimId)) return;
    let live = true;
    api.get<Row>(`/claims/${claimId}`).then((d) => {
      const ev: Row[] = d.versions?.[0]?.evidence ?? [];
      const seen = new Set<string>();
      const rank: Record<string, number> = { supports: 0, challenges: 1, context: 2 };
      const out = ev.filter((e) => e.url && !seen.has(e.url) && seen.add(e.url))
        .sort((x, y) => (rank[x.relation] ?? 3) - (rank[y.relation] ?? 3));
      claimSources.set(claimId, out);
      if (live) setList(out);
    }).catch(() => { if (live) setList([]); });
    return () => { live = false; };
  }, [claimId, on]);
  return list;
}

const RELATION: Record<string, string> = { challenges: "Challenges it", context: "Context" };
const sourcesHead = (list: Row[] | null) => {
  if (list === null) return "Sources";
  const n = list.length, backing = list.filter((x) => x.relation === "supports").length;
  if (n === 0) return "No source linked";
  if (backing === n) return n === 1 ? "1 source backs it" : `${n} sources back it`;
  return `${n} ${n === 1 ? "source" : "sources"}, ${backing} backing it`;
};

/** A claim beside the answer: two lines when closed; open, the whole claim with its limits and sources. */
function MarginNote({ c, num, ws, on, compact, onPick }: { c: Row; num: number; ws: string; on: boolean; compact?: boolean; onPick: () => void }) {
  const conf = c.confidence ? c.confidence[0].toUpperCase() + c.confidence.slice(1) : null;
  const sources = useClaimSources(c.claim_id, on);
  const limits: string[] = (c.limitations ?? []).filter(Boolean);
  const small = compact && !on;
  // One line: the confidence (or the challenge) becomes a dot, and the rest waits until the note is opened.
  const dot = c.flag ? "flagged" : c.confidence ?? "";
  const dotTitle = [c.flag ? "Challenged" : conf && `${conf} confidence`, c.status === "provisional" && "provisional"].filter(Boolean).join(", ");
  return (
    <div className={`note-card${on ? " on" : ""}${small ? " small" : ""}`} data-num={num}>
      <button className="note-main" aria-expanded={on} onClick={onPick} title={on ? "Close" : "Open the whole claim"}>
        <b className="note-n">{num}</b><span>{c.statement}</span>
        {small && dot && <i className={`note-dot ${dot}`} title={dotTitle} aria-label={dotTitle} />}
      </button>
      {on && (
        <div className="note-more">
          {limits.length > 0 && <div><span className="note-k">Limits</span>
            <ul>{limits.map((x) => <li key={x}>{x}</li>)}</ul></div>}
          <div><span className="note-k">{sourcesHead(sources)}</span>
            {sources === null ? <span className="muted">Loading…</span> : sources.length > 0 && (
              <ul className="note-src">{sources.slice(0, 4).map((x) => (
                <li key={x.url}>{x.relation !== "supports" && <span className={`note-rel ${x.relation}`}>{RELATION[x.relation] ?? x.relation}</span>}
                  <a href={x.url} target="_blank" rel="noreferrer" title={x.url}>{x.domain ?? x.url}</a>
                  {x.locator && <span className="muted"> · {x.locator}</span>}</li>))}
                {sources.length > 4 && <li className="muted">and {sources.length - 4} more</li>}</ul>)}
          </div>
        </div>)}
      {!small && <div className="note-foot">
        {c.flag ? <FlagTag flag={c.flag} /> : conf && <span className={`conf ${c.confidence}`}>{conf} confidence</span>}
        {c.status === "provisional" && <span className="warn-text">provisional</span>}
        <span className="grow" />
        <a href={`#/${ws}/knowledge/${c.claim_id}`}>How we know</a>
      </div>}
    </div>
  );
}

// --------------------------------------------------------------------------- composer

/** The message box. ``minLength``: a new conversation needs a question of a few characters; a reply in one ("6",
 *  "yes") needs one. */
export function Composer({ onAsk, busy, placeholder, note, autoFocus, minLength = 3 }:
  { onAsk: (q: string) => void; busy?: boolean; placeholder: string; note?: string; autoFocus?: boolean; minLength?: number }) {
  const [q, setQ] = useState("");
  const [effort, setEffort, configured] = useEffort();
  const input = useRef<HTMLTextAreaElement>(null);
  useAutoGrow(input, q);
  useEffect(() => {
    const f = () => input.current?.focus();
    window.addEventListener(ASK_EVENT, f);
    return () => window.removeEventListener(ASK_EVENT, f);
  }, []);
  useEffect(() => { if (autoFocus) input.current?.focus(); }, [autoFocus]);
  const submit = (e?: FormEvent) => {
    e?.preventDefault();
    const v = q.trim();
    if (v.length < minLength || busy) return;
    setQ("");
    onAsk(v);
  };
  return (
    <form className="composer" onSubmit={submit}>
      <label htmlFor="ask-input" className="sr-only">{placeholder}</label>
      <textarea id="ask-input" ref={input} rows={1} value={q} placeholder={placeholder} disabled={busy}
        onChange={(e) => setQ(e.target.value)}
        onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); submit(); } }} />
      <div className="composer-bar">
        {note && <span className="composer-note">{note}</span>}
        <span className="grow" />
        {configured && <EffortMenu effort={effort} onChange={(e) => { setEffort(e); input.current?.focus(); }} disabled={busy} />}
        <button type="submit" className="send" aria-label="Ask" disabled={busy || q.trim().length < minLength}>
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" aria-hidden="true"><path d="M5 12h14M13 6l6 6-6 6" /></svg>
        </button>
      </div>
    </form>
  );
}

const EFFORT_HINT: Record<string, string> = {
  low: "Fastest and cheapest",
  medium: "Thinks a little more",
  high: "Thinks longer, up to 5 searches",
  xhigh: "Deeper reasoning, slower",
  max: "Most thorough, slowest",
};

function EffortBars({ level }: { level: string }) {
  const n = EFFORTS.indexOf(level) + 1;
  return (
    <svg className="effort-bars" width="14" height="12" viewBox="0 0 14 12" aria-hidden="true">
      {[0, 1, 2, 3, 4].map((i) => <rect key={i} x={i * 3} y={9 - i * 2} width="2" height={3 + i * 2} rx="0.8" className={i < n ? "on" : ""} />)}
    </svg>
  );
}

function EffortMenu({ effort, onChange, disabled }: { effort: string; onChange: (e: string) => void; disabled?: boolean }) {
  const [open, setOpen] = useState(false);
  const [up, setUp] = useState(false);
  const root = useRef<HTMLDivElement>(null), button = useRef<HTMLButtonElement>(null), list = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const out = (e: PointerEvent) => { if (!root.current?.contains(e.target as Node)) setOpen(false); };
    document.addEventListener("pointerdown", out);
    list.current?.querySelector<HTMLButtonElement>('[aria-checked="true"]')?.focus();
    return () => document.removeEventListener("pointerdown", out);
  }, [open]);
  const toggle = () => {
    // In the dock at the bottom of the screen the menu opens upwards.
    const r = button.current?.getBoundingClientRect();
    setUp(!!r && r.bottom + 260 > window.innerHeight);
    setOpen(!open);
  };
  const close = () => { setOpen(false); button.current?.focus(); };
  const move = (e: React.KeyboardEvent) => {
    if (e.key === "Escape" && open) { e.stopPropagation(); close(); return; }
    if (!open || (e.key !== "ArrowDown" && e.key !== "ArrowUp")) return;
    e.preventDefault();
    const items = [...(list.current?.querySelectorAll<HTMLButtonElement>("button") ?? [])];
    const i = items.indexOf(document.activeElement as HTMLButtonElement);
    items[(i + (e.key === "ArrowDown" ? 1 : items.length - 1)) % items.length]?.focus();
  };
  return (
    <div className="effort-menu" ref={root} onKeyDown={move}
      onBlur={(e) => { if (e.relatedTarget && !root.current?.contains(e.relatedTarget as Node)) setOpen(false); }}>
      <button type="button" ref={button} className="effort-pill" aria-haspopup="true" aria-expanded={open} disabled={disabled}
        aria-label={`Claude's effort: ${effort}. Change`} title="Claude's effort for your next question" onClick={toggle}>
        <EffortBars level={effort} /><span className="effort-label">Effort</span><span className="effort-value">{effort}</span>
        <svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.6" aria-hidden="true"><path d={up && open ? "M6 15l6-6 6 6" : "M6 9l6 6 6-6"} /></svg>
      </button>
      {open && (
        <div ref={list} className={`effort-pop${up ? " up" : ""}`} role="menu" aria-label="Claude's effort">
          <div className="effort-pop-head">Claude's effort</div>
          {EFFORTS.map((x) => (
            <button type="button" key={x} role="menuitemradio" aria-checked={x === effort} onClick={() => { onChange(x); setOpen(false); }}>
              <EffortBars level={x} />
              <span className="grow"><span className="effort-name">{x}</span><span className="effort-hint">{EFFORT_HINT[x]}</span></span>
              {x === effort && <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.6" aria-hidden="true"><path d="M5 12l5 5 9-10" /></svg>}
            </button>))}
          <p className="effort-foot">Higher effort is slower and costs more.</p>
        </div>)}
    </div>
  );
}

async function copyThread(t: Row) {
  const lines: string[] = [`# ${t.title}`, ""];
  const sources = new Map<string, number>();
  for (const turn of t.turns) {
    lines.push(`## ${turn.question}`, "");
    const byN: Record<number, Row> = Object.fromEntries(turn.citations.map((c: Row) => [c.n, c]));
    lines.push(turn.answer_md.replace(/\[(\d{1,3})\]/g, (m: string, n: string) => {
      const c = byN[Number(n)];
      if (!c) return m;
      if (!sources.has(c.claim_id)) sources.set(c.claim_id, sources.size + 1);
      return `[${sources.get(c.claim_id)}]`;
    }), "");
  }
  const all = new Map(t.turns.flatMap((x: Row) => x.citations.map((c: Row) => [c.claim_id, c.statement] as [string, string])));
  if (sources.size) {
    lines.push("Claims cited:", "");
    for (const [id, n] of sources) lines.push(`${n}. ${all.get(id)}`);
  }
  await navigator.clipboard.writeText(lines.join("\n"));
}
