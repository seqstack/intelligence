// Open conversations, Save this and Dive deeper (plans/conversations.md): the parts the Ask page adds.
import { useEffect, useMemo, useState } from "react";
import DOMPurify from "dompurify";
import { marked } from "marked";
import { api, TERMINAL, type Row } from "../api";
import { Badge, Markdown, Modal, toast, useAction, When } from "../ui";

// --------------------------------------------------------------------------- how a new conversation answers

export type Talk = "knowledge" | "open";
const TALK_KEY = "ask.talk", WEB_KEY = "ask.web", TALK_EVENT = "ask-talk";

export function storedTalk(): { talk: Talk; web: boolean } {
  return { talk: localStorage.getItem(TALK_KEY) === "open" ? "open" : "knowledge", web: localStorage.getItem(WEB_KEY) !== "off" };
}

export function useTalk(): [{ talk: Talk; web: boolean }, (t: Talk) => void, (w: boolean) => void] {
  const [v, setV] = useState(storedTalk());
  useEffect(() => {
    const f = () => setV(storedTalk());
    window.addEventListener(TALK_EVENT, f);
    return () => window.removeEventListener(TALK_EVENT, f);
  }, []);
  const save = (k: string, x: string) => { localStorage.setItem(k, x); window.dispatchEvent(new Event(TALK_EVENT)); };
  return [v, (t) => save(TALK_KEY, t), (w) => save(WEB_KEY, w ? "on" : "off")];
}

/** My encyclopedia or open conversation, and for an open one whether Claude may search the web. */
export function TalkSwitch({ talk, web, onTalk, onWeb, disabled }:
  { talk: Talk; web: boolean; onTalk?: (t: Talk) => void; onWeb: (w: boolean) => void; disabled?: boolean }) {
  return (
    <div className="talk-switch">
      {onTalk && (
        <div className="segmented" role="radiogroup" aria-label="How Claude answers">
          {([["knowledge", "My encyclopedia"], ["open", "Open conversation"]] as const).map(([k, label]) => (
            <button key={k} type="button" role="radio" aria-checked={talk === k} className={talk === k ? "on" : ""}
              disabled={disabled} onClick={() => onTalk(k)}>{label}</button>))}
        </div>)}
      {talk === "open" && (
        <label className="inline web-toggle" title="Claude may run a few web searches before answering ($0.01 each)">
          <input type="checkbox" checked={web} disabled={disabled} onChange={(e) => onWeb(e.target.checked)} />
          Search the web</label>)}
    </div>
  );
}

export const TALK_HINT: Record<Talk, string> = {
  knowledge: "Answers come only from claims you reviewed, each one cited.",
  open: "Claude answers from your encyclopedia first, then its own knowledge and the web. Each part is marked: checked claims, web pages, your notes, and unmarked text that is Claude's own and unchecked.",
};

// --------------------------------------------------------------------------- source markers

const esc = (s: string) => s.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]!));
const host = (url: string) => { try { return new URL(url).hostname.replace(/^www\./, ""); } catch { return url; } };

/** Turn the markers left in sanitised answer HTML into links: [n] a checked claim, [wN] a web page, [oN] your note. */
export function markers(html: string, turn: Row, ws: string, claims = true): string {
  const byN: Record<number, Row> = Object.fromEntries((turn.citations ?? []).map((c: Row) => [c.n, c]));
  const web: Record<number, Row> = Object.fromEntries((turn.web_sources ?? []).map((s: Row) => [s.n, s]));
  const notes: Record<number, Row> = Object.fromEntries((turn.notes_used ?? []).map((n: Row) => [n.n, n]));
  let out = html.replace(/\s*\[w(\d{1,3})\]/g, (_m, n) => {
    const s = web[Number(n)];
    if (!s || !/^https?:\/\//.test(s.url)) return "";
    return ` <a class="src-mark web" href="${esc(s.url)}" target="_blank" rel="noopener noreferrer" title="${esc(s.title)}">${esc(host(s.url))}</a>`;
  }).replace(/\s*\[o(\d{1,3})\]/g, (_m, n) => {
    const x = notes[Number(n)];
    if (!x) return "";
    const href = x.project_id ? `#/${esc(x.workspace_id ?? ws)}/project/${esc(x.project_id)}` : `#/${esc(ws)}/project`;
    return ` <a class="src-mark note" href="${href}" title="Your ${esc(x.kind)}: ${esc(x.text)}">your note</a>`;
  });
  if (claims) out = out.replace(/\s*\[(\d{1,3})\]/g, (_m, n) => {
    const c = byN[Number(n)];
    if (!c) return "";
    return ` <a class="cite-n${c.flag ? " flagged" : ""}" href="#/${esc(ws)}/knowledge/${esc(c.claim_id)}" title="${esc(c.statement)}">${n}</a>`;
  });
  return out;
}

/** An open conversation's answer: full markdown (tables too) with its markers. */
export function OpenAnswer({ turn, ws }: { turn: Row; ws: string }) {
  const html = useMemo(() => markers(DOMPurify.sanitize(marked.parse(turn.answer_md ?? "", { async: false }) as string), turn, ws),
    [turn, ws]);
  return <div className="md open-answer" dangerouslySetInnerHTML={{ __html: html }} />;
}

/** Where an answer's marked parts came from: checked claims, web pages, your notes. Unmarked text is Claude's own. */
export function Sources({ turn, ws, claims = true }: { turn: Row; ws: string; claims?: boolean }) {
  const cites: Row[] = claims ? turn.citations ?? [] : [];
  const web: Row[] = turn.web_sources ?? [], notes: Row[] = turn.notes_used ?? [];
  if (!cites.length && !web.length && !notes.length) return null;
  return (
    <aside className="sources" aria-label="Where this answer comes from">
      {cites.length > 0 && <div className="src-group">
        <span className="gap-kicker">Checked claims</span>
        {cites.map((c) => <div key={c.n} className="src-row"><b className="note-n">{c.n}</b><span className="grow">{c.statement}</span>
          <a href={`#/${ws}/knowledge/${c.claim_id}`}>How we know</a></div>)}
      </div>}
      {web.length > 0 && <div className="src-group">
        <span className="gap-kicker web">From the web, not checked</span>
        {web.map((s) => <div key={s.n} className="src-row"><span className="src-host">{host(s.url)}</span>
          <a className="grow" href={s.url} target="_blank" rel="noopener noreferrer">{s.title}</a></div>)}
      </div>}
      {notes.length > 0 && <div className="src-group">
        <span className="gap-kicker note">Your notes</span>
        {notes.map((n) => <div key={n.n} className="src-row"><Badge tone="muted">{n.kind}</Badge><span className="grow">{n.text}</span>
          {n.project_id && <a href={`#/${n.workspace_id ?? ws}/project/${n.project_id}`}>{n.project_title ?? "Project"}</a>}</div>)}
      </div>}
    </aside>
  );
}

// --------------------------------------------------------------------------- research from the conversation

const PURPOSE: Record<string, string> = { deeper: "Dive deeper", check_facts: "Facts from Save this, being checked" };

/** Runs started from this conversation, each with its report once it has one. */
export function Runs({ runs, ws }: { runs: Row[]; ws: string }) {
  if (!runs.length) return null;
  return (
    <section className="conv-runs" aria-label="Research from this conversation">
      <h2 className="conv-label">Research from this conversation</h2>
      {runs.map((r, i) => {
        const done = TERMINAL.has(r.status);
        return (
          <article key={r.id} className="run-card">
            <div className="run-card-head">
              <span className="gap-kicker">{PURPOSE[r.purpose] ?? "Research"}</span>
              <Badge>{r.status}</Badge>
              <span className="muted small">{r.mode} · started <When at={r.created_at} />
                {Number(r.findings) > 0 && ` · ${r.findings} findings, ${r.claims} in your knowledge`}</span>
              <span className="grow" />
              <a href={`#/${r.workspace_id}/studio/${r.id}`}>{done ? "Open the research" : "Watch it"}</a>
            </div>
            <p className="run-q">{r.purpose === "check_facts" ? r.title : r.prompt}</p>
            {r.report ? (
              <details open={i === runs.length - 1}>
                <summary>The report</summary>
                <Markdown text={r.report} />
              </details>
            ) : !done && <p className="muted small">The report appears here when the run finishes. Today will say so too.</p>}
          </article>
        );
      })}
    </section>
  );
}

/** A research run shown in the conversation where it was started: compact, with its report a click away. */
export function RunCard({ r, open, onToggle }: { r: Row; open: boolean; onToggle: (open: boolean) => void }) {
  const done = TERMINAL.has(r.status);
  return (
    <article className="run-card run-inline" id={`run-${r.id}`} aria-label="Research from this conversation">
      <div className="run-card-head">
        <span className="gap-kicker">Research · {PURPOSE[r.purpose] ?? "from this conversation"}</span>
        <Badge>{r.status}</Badge>
        <span className="muted small">started <When at={r.created_at} />
          {done && r.finished_at && <> · finished <When at={r.finished_at} /></>}
          {Number(r.findings) > 0 && ` · ${r.findings} findings, ${r.claims} added to your knowledge`}</span>
      </div>
      <p className="run-q">{r.purpose === "check_facts" ? r.title : r.prompt}</p>
      {r.report ? (
        <details open={open} onToggle={(e) => onToggle((e.currentTarget as HTMLDetailsElement).open)}>
          <summary>{open ? "Hide the report" : "Read the report"}
            <a className="run-open" href={`#/${r.workspace_id}/studio/${r.id}`} onClick={(e) => e.stopPropagation()}>Open the research</a></summary>
          <Markdown text={r.report} />
        </details>
      ) : <p className="muted small">{!done && "The report appears here when the run finishes. A note at the end of the conversation will say so. "}
        <a href={`#/${r.workspace_id}/studio/${r.id}`}>{done ? "Open the research" : "Watch it"}</a></p>}
    </article>
  );
}

// --------------------------------------------------------------------------- Save this

/** What Save this kept: the project, your notes, and the facts sent to be checked. */
export function SaveResult({ r, onClose }: { r: Row; onClose: () => void }) {
  return (
    <aside className="save-result" aria-live="polite">
      <div className="run-card-head"><span className="gap-kicker">Saved</span><span className="grow" />
        <button className="ghost small" onClick={onClose} aria-label="Close">✕</button></div>
      <p>Project <a href={`#/${r.workspace_id}/project/${r.project.id}`}><b>{r.project.title}</b></a> saved.</p>
      {r.notes.length > 0 ? (
        <div><span className="muted small">{r.notes.length === 1 ? "One of your decisions and preferences" : `${r.notes.length} of your decisions and preferences`}, kept as yours (never checked):</span>
          <ul className="save-notes">{r.notes.map((n: Row) => <li key={n.id}><Badge tone="muted">{n.kind}</Badge> {n.text}</li>)}</ul></div>
      ) : <p className="muted small">No new decisions or preferences to keep.</p>}
      {r.facts.length > 0 ? (
        <p className="small">{r.facts.length} {r.facts.length === 1 ? "fact" : "facts"} the conversation relied on went to a research run. It finds a source
          for each, and only those that pass the check enter your encyclopedia. <a href={`#/${r.workspace_id}/studio/${r.check_job_id}`}>Watch the check</a></p>
      ) : <p className="muted small">No new facts to check.</p>}
    </aside>
  );
}

// --------------------------------------------------------------------------- Dive deeper

const MODES: [string, string][] = [
  ["auto", "The lead decides how many agents"], ["quick", "One agent, quick"],
  ["research", "A few agents, fixed limits"], ["evidence_review", "Most thorough, high effort"],
];

/** Agree the question first: Claude proposes questions from the conversation; you pick, edit or write your own. */
export function DeeperDialog({ threadId, onClose, onStarted }: { threadId: string; onClose: () => void; onStarted: (r: Row) => void }) {
  const [hint, setHint] = useState("");
  const [proposal, setProposal] = useState<Row | null>(null);
  const [pick, setPick] = useState(0);
  const [q, setQ] = useState("");
  const [mode, setMode] = useState("auto");
  const [failed, setFailed] = useState(false);
  const ask = useAction(), start = useAction();
  const suggest = async (h = hint) => {
    setFailed(false);
    const r = await ask.run(() => api.post(`/threads/${threadId}/deeper/questions`, { hint: h }));
    if (!r) { setFailed(true); return; }
    setProposal(r);
    setPick(0);
    setQ(r.questions[0]?.question ?? "");
  };
  useEffect(() => { suggest(""); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, []);
  const go = async () => {
    const r = await start.run(() => api.post(`/threads/${threadId}/deeper`, { prompt: q.trim(), mode }), "Research started");
    if (r) onStarted(r);
  };
  return (
    <Modal title="Dive deeper" onClose={onClose} wide>
      <p className="muted small">Claude read the conversation and suggests what to research. Pick one, edit it or write your own.
        The run gets a brief of the conversation, and its report comes back here.</p>
      {!proposal ? (
        <div className="deeper-wait" aria-busy={!failed}>{failed ? <button onClick={() => suggest()}>Try again</button> :
          <><span className="pulse" /> Reading the conversation…</>}</div>
      ) : (<>
        <div className="deeper-qs" role="radiogroup" aria-label="Suggested questions">
          {proposal.questions.map((x: Row, i: number) => (
            <button key={i} type="button" role="radio" aria-checked={pick === i} className={`deeper-q${pick === i ? " on" : ""}`}
              onClick={() => { setPick(i); setQ(x.question); }}>
              <span className="deeper-q-text">{x.question}</span>
              <span className="muted small">{x.why}{x.scope && <> · <i>{x.scope}</i></>}</span>
            </button>))}
        </div>
        <label className="field"><span className="small muted">The question to research</span>
          <textarea rows={3} value={q} onChange={(e) => { setQ(e.target.value); setPick(-1); }} /></label>
        <div className="deeper-row">
          <label className="field"><span className="small muted">Research mode</span>
            <select value={mode} onChange={(e) => setMode(e.target.value)}>
              {MODES.map(([k, h]) => <option key={k} value={k}>{k}: {h}</option>)}
            </select></label>
        </div>
        {proposal.brief && <details className="deeper-brief"><summary>What the researchers get from this conversation</summary>
          <p className="small">{proposal.brief}</p></details>}
        <div className="deeper-foot">
          <input value={hint} placeholder="Something else in mind? Say it and get new suggestions" onChange={(e) => setHint(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Enter" && hint.trim()) { e.preventDefault(); setProposal(null); suggest(hint); } }} />
          <button disabled={ask.busy || !hint.trim()} onClick={() => { setProposal(null); suggest(hint); }}>Suggest again</button>
          <span className="grow" />
          <button className="primary" disabled={start.busy || q.trim().length < 8} onClick={go}>{start.busy ? "Starting…" : "Start research"}</button>
        </div>
      </>)}
    </Modal>
  );
}

// --------------------------------------------------------------------------- Make this a skill

/** The conversation's procedure as a skill. Its facts are checked into the encyclopedia first, and the skill is written
 * once they are checked, resting on those that held. */
export function SkillDialog({ threadId, onClose, onStarted }: { threadId: string; onClose: () => void; onStarted: () => void }) {
  const [r, setR] = useState<Row | null>(null);
  const make = useAction();
  const go = async () => {
    const out = await make.run(() => api.post(`/threads/${threadId}/skill`, {}));
    if (out) { setR(out); if (out.skill_job_id) onStarted(); }
  };
  const ws = r?.workspace_id ?? "main";
  return (
    <Modal title="Make this a skill" onClose={onClose}>
      {!r ? <>
        <p className="small">Claude reads the conversation and writes down the procedure you worked out, so an agent or
          one of your apps can follow it on a new case.</p>
        <ol className="skill-how small">
          <li>The facts the steps rely on are checked against sources. Those that hold go into your encyclopedia, like any other facts.</li>
          <li>Your own rules from the conversation are kept as your notes.</li>
          <li>Then the skill is written, resting on the checked facts, and tested before it is used. You'll find it under Skills.</li>
        </ol>
        <div className="row">{make.busy ? <span className="deeper-wait" aria-busy="true"><span className="pulse" /> Reading the conversation…</span>
          : <button className="primary" onClick={go}>Make the skill</button>}</div>
      </> : !r.skill_job_id ? <>
        <p>No skill: {r.why_not}</p>
        <div className="row"><button onClick={onClose}>Close</button></div>
      </> : <>
        <p><b>{r.name}</b> is on its way.</p>
        {r.checking.length > 0 ? <>
          <p className="small">{r.checking.length} {r.checking.length === 1 ? "fact is" : "facts are"} being checked for your encyclopedia first.
            The skill is written once {r.checking.length === 1 ? "it is" : "they are"} checked and rests on those that hold; the rest are listed on the skill as not confirmed.</p>
          <ul className="skill-facts small">{r.checking.map((f: string) => <li key={f}>{f}</li>)}</ul></>
          : r.facts.length > 0 ? <p className="small">Its facts were already sent to be checked when you saved the conversation; it is written once that check is done.</p>
          : <p className="small">The steps state no facts to check, so it is written now.</p>}
        {r.judgements.length > 0 && <p className="small">Kept as your notes: {r.judgements.map((j: string) => `“${j}”`).join(", ")}</p>}
        <div className="row wrap">
          {r.check_job_id && <a className="button" href={`#/${ws}/studio/${r.check_job_id}`}>Watch the fact check</a>}
          <a className="button" href={`#/${ws}/studio/${r.skill_job_id}`}>The skill writer</a>
          <button onClick={onClose}>Close</button></div>
      </>}
    </Modal>
  );
}

/** Ask the server once that this conversation's finished reports were seen, so they leave Today. */
export function useSeenReports(threadId: string | undefined, runs: Row[] | undefined) {
  const withReport = (runs ?? []).filter((r) => r.report).length;
  useEffect(() => {
    if (threadId && withReport) api.post(`/threads/${threadId}/seen`).catch(() => undefined);
  }, [threadId, withReport]);
}

export function savedToast(r: Row) {
  toast(`Saved: ${r.notes.length} ${r.notes.length === 1 ? "note" : "notes"}, ${r.facts.length} ${r.facts.length === 1 ? "fact" : "facts"} sent to be checked`);
}
