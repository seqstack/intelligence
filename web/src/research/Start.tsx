import { useEffect, useMemo, useRef, useState } from "react";
import { api, type Row, TERMINAL } from "../api";
import { go } from "../App";
import { clock, useElapsed, useLive, verb } from "../live";
import { Badge, Empty, tidyTitle, toast, useAction, useLoad, usePoll, When } from "../ui";
import { cost, count } from "./model";
import { PrismBand, spectrum } from "./Prism";

const MODES: { key: string; name: string; cost: string; text: string; rays: number }[] = [
  { key: "auto", name: "Auto", cost: "no limit", text: "Claude decides how many agents it needs.", rays: 34 },
  { key: "quick", name: "Quick", cost: "up to $2", text: "One agent, a few minutes.", rays: 1 },
  { key: "research", name: "Research", cost: "up to $5", text: "A lead and up to three helpers at once.", rays: 4 },
  { key: "evidence_review", name: "Evidence review", cost: "up to $8", text: "The thorough one, up to three at once.", rays: 4 },
];
const KINDS = ["verification", "recheck", "wiki_organize", "topic_article", "topic_banner", "ask", "skill_author", "eval_author",
  "evaluation", "skill_apply", "reflection"];

/** A link that opens this page with a question already written. */
export const askLink = (ws: string, q: string) => `#/${ws}/studio/new?q=${encodeURIComponent(q)}`;

/** The question comes first. What it finds goes into the encyclopedia, where the organiser places it. */
export function Start({ ws, draft, reloadWs }: { ws: Row; draft: string; reloadWs: () => void }) {
  const [prompt, setPrompt] = useState(draft);
  const [mode, setMode] = useState("auto");
  const [problem, setProblem] = useState("");
  const [finding, setFinding] = useState(false);
  const box = useRef<HTMLTextAreaElement>(null);
  const open = useLoad(() => api.get<Row[]>("/open-questions"), []);
  const [more, setMore] = useState(false);
  const live = useLive().find((j) => ["research", "maintenance", "verification"].includes(j.kind));
  const rays = useMemo(() => spectrum(MODES.find((m) => m.key === mode)!.rays), [mode]);

  useEffect(() => { setPrompt(draft); if (draft) box.current?.focus(); }, [draft]);
  useEffect(() => {
    const el = box.current;
    if (!el) return;
    const fit = () => { el.style.height = "auto"; el.style.height = `${el.scrollHeight}px`; };
    fit();
    window.addEventListener("resize", fit);
    return () => window.removeEventListener("resize", fit);
  }, [prompt]);
  useEffect(() => setProblem(""), [prompt, mode]);

  const start = async () => {
    const q = prompt.trim();
    if (finding || q.length < 3) return;
    setFinding(true);
    try {
      const r = await api.post("/research", { prompt: q, mode });
      toast("Research started");
      go({ ws: r.workspace_id ?? ws.id, section: "studio", id: r.id });
    } catch (e) {
      setProblem(e instanceof Error ? e.message : String(e));
    }
    setFinding(false);
  };
  const questions = (open.data ?? []).slice(0, more ? 12 : 3);
  const size = prompt.length <= 60 ? "xl" : prompt.length <= 140 ? "l" : prompt.length <= 400 ? "m" : "s";
  return (
    <div className="r-page r-start">
      {live && <div className="r-bar"><LiveLink j={live} /></div>}
      <form onSubmit={(e) => { e.preventDefault(); start(); }}>
        <div className="r-ask">
          <h1 id="r-ask-h">What do you want to find out?</h1>
          <textarea ref={box} className={size} rows={1} aria-labelledby="r-ask-h" placeholder="Write your question here" value={prompt} readOnly={finding}
            onChange={(e) => setPrompt(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) { e.preventDefault(); start(); } }} />
        </div>
        <PrismBand colors={rays} height={214} />
        <div className="r-choose">
          <p id="r-where-note" role="status" className={problem ? "warn-text" : ""}>{problem || "What it finds goes into your encyclopedia, on the pages it belongs to."}</p>
          <DepthMenu mode={mode} onChange={setMode} disabled={finding} />
          <button className="primary r-go" aria-describedby="r-where-note" disabled={finding || prompt.trim().length < 3}>{finding ? "Starting…" : "Start research"}</button>
        </div>
      </form>
      <div className="r-under">
        <section aria-labelledby="r-open-h">
          <h2 id="r-open-h">{questions.length ? "Left open by earlier research" : "Nothing left open yet"}</h2>
          {questions.length > 0 ? (
            <ul className="r-questions">{questions.map((q) => (
              <li key={q.text}><a href={askLink(ws.id, q.text)}>{q.text}</a></li>))}</ul>
          ) : <p className="muted">Questions a run can't answer are kept here for next time.</p>}
          {(open.data?.length ?? 0) > 3 && <div className="row wrap">
            <button className="ghost small" onClick={() => setMore(!more)}>{more ? "Show fewer" : `Show ${open.data!.length - 3} more`}</button></div>}
        </section>
        <Publish ws={ws} reloadWs={reloadWs} />
      </div>
      <Earlier here={ws.id} />
    </div>
  );
}

/** How deep a run looks. Auto almost always; the others are there for a cheap answer or a thorough one, with their limit. */
function DepthMenu({ mode, onChange, disabled }: { mode: string; onChange: (m: string) => void; disabled?: boolean }) {
  const [open, setOpen] = useState(false);
  const [up, setUp] = useState(false);
  const root = useRef<HTMLDivElement>(null), button = useRef<HTMLButtonElement>(null), list = useRef<HTMLDivElement>(null);
  const cur = MODES.find((m) => m.key === mode) ?? MODES[0];
  useEffect(() => {
    if (!open) return;
    const out = (e: PointerEvent) => { if (!root.current?.contains(e.target as Node)) setOpen(false); };
    document.addEventListener("pointerdown", out);
    list.current?.querySelector<HTMLButtonElement>('[aria-checked="true"]')?.focus();
    return () => document.removeEventListener("pointerdown", out);
  }, [open]);
  const toggle = () => {
    const r = button.current?.getBoundingClientRect();
    setUp(!!r && r.bottom + 330 > window.innerHeight && r.top > 330);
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
    <div className="effort-menu r-depth" ref={root} onKeyDown={move}
      onBlur={(e) => { if (e.relatedTarget && !root.current?.contains(e.relatedTarget as Node)) setOpen(false); }}>
      <button type="button" ref={button} className="effort-pill" aria-haspopup="true" aria-expanded={open} disabled={disabled}
        aria-label={`How deep it looks: ${cur.name}, ${cur.cost}. Change`} title="How deep the research looks" onClick={toggle}>
        <span className="effort-label">Depth</span><span className="effort-value">{cur.name}</span>
        {cur.key !== "auto" && <span className="r-depth-cost">{cur.cost}</span>}
        <svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.6" aria-hidden="true"><path d={up && open ? "M6 15l6-6 6 6" : "M6 9l6 6 6-6"} /></svg>
      </button>
      {open && (
        <div ref={list} className={`effort-pop r-depth-pop${up ? " up" : ""}`} role="menu" aria-label="How deep should it look?">
          <div className="effort-pop-head">How deep should it look?</div>
          {MODES.map((m) => (
            <button type="button" key={m.key} role="menuitemradio" aria-checked={m.key === mode} onClick={() => { onChange(m.key); close(); }}>
              <span className="grow"><span className="effort-name">{m.name}<span className="r-depth-cost">{m.cost}</span></span>
                <span className="effort-hint">{m.text}</span></span>
              {m.key === mode && <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.6" aria-hidden="true"><path d="M5 12l5 5 9-10" /></svg>}
            </button>))}
          <p className="effort-foot">The limit is what a run may spend at most. Auto has none: Claude decides how many agents it needs.</p>
        </div>)}
    </div>
  );
}

/** Whether findings that pass go live by themselves. */
function Publish({ ws, reloadWs }: { ws: Row; reloadWs: () => void }) {
  const { run, busy } = useAction();
  const on = ws.config?.auto_publish !== false;
  return (
    <label className="r-publish">
      <input type="checkbox" checked={on} disabled={busy} onChange={(e) => {
        const next = e.target.checked;
        run(() => api.patch(`/workspaces/${ws.id}/config`, { config: { auto_publish: next } }),
          next ? "Findings that pass the check will be published" : "Findings will wait for your review").then(reloadWs);
      }} />
      <span>Publish what passes the check<small>{on ? "Turn this off to approve each finding yourself." : "You approve each finding yourself."}</small></span>
    </label>
  );
}

function LiveLink({ j }: { j: Row }) {
  const secs = useElapsed(j.started_at);
  return <a className="r-live" href={`#/${j.workspace_id}/studio/${j.id}`}><span className="live-dot" aria-hidden="true" />
    <span><b>Watch the live run</b> <span className="muted">{verb(j)}</span></span><span className="mono">{clock(secs)}</span></a>;
}

function Earlier({ here }: { here: string }) {
  const [kind, setKind] = useState("research,maintenance");
  const [shown, setShown] = useState(10);
  const jobs = useLoad(() => api.get<Row[]>(`/jobs?${new URLSearchParams({ ...(kind && { kind }) })}`), [kind]);
  usePoll(jobs.reload, (jobs.data ?? []).some((j) => !TERMINAL.has(j.status)) ? 4000 : 20000);
  const list = jobs.data ?? [];
  return (
    <section className="r-earlier" aria-labelledby="r-earlier-h">
      <header><h2 id="r-earlier-h">Earlier runs</h2><span className="grow" />
        <select value={kind} onChange={(e) => { setKind(e.target.value); setShown(10); }} aria-label="Which runs to show">
          <option value="research,maintenance">Research</option>
          <option value="">Everything the agents did</option>
          {KINDS.map((k) => <option key={k} value={k}>{k.replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase())}</option>)}
        </select></header>
      <ul>{list.slice(0, shown).map((j) => (
        <li key={j.id}><a href={`#/${j.workspace_id ?? here}/studio/${j.id}`}>
          <span className="t">{tidyTitle(j.title)}</span>
          <span className="res">{outcome(j)}</span>
          <span className="n">{["research", "maintenance"].includes(j.kind) ? count(Number(j.helpers) + 1, "agent") : j.kind.replace(/_/g, " ")}</span>
          <span className="n">{cost(j.notional_cost_usd)}</span>
          <span className="n"><When at={j.created_at} /></span>
        </a></li>))}</ul>
      {list.length > shown && <button className="ghost small" onClick={() => setShown(shown + 20)}>Show {Math.min(20, list.length - shown)} older runs</button>}
      {jobs.data && list.length === 0 && <Empty>No runs yet. Your first question starts one.</Empty>}
      {!jobs.data && <Empty>{jobs.error ?? "Loading…"}</Empty>}
    </section>
  );
}

function outcome(j: Row) {
  if (j.pending > 0 && TERMINAL.has(j.status)) return <Badge tone="info">{`${j.pending} to review`}</Badge>;
  if (j.status === "published" || j.status === "review_ready") return Number(j.checked) ? `${j.held} of ${j.checked} held` : "No findings";
  return <Badge>{j.status}</Badge>;
}
