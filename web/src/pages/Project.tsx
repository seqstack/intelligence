// A project saved from a conversation (plans/learning-plans.md): where it stands and what's next, the plan, what it
// added to the encyclopedia, with your notes, its research and the conversation alongside.
import { useEffect, useState } from "react";
import { api, type Row } from "../api";
import { go, type PageProps } from "../App";
import { Empty, Markdown, pageTitle, toast, useAction, useLoad, usePoll, When } from "../ui";
import { startAsk } from "./Ask";
import { DeeperDialog, savedToast } from "./conversation";
import { lessonHref, lessonInHash, StageLesson, StagePages, stageName } from "./StageLesson";

export default function Project({ ws, id }: PageProps) {
  return id ? <One id={id} ws={ws.id} /> : <All ws={ws.id} />;
}

// --------------------------------------------------------------------------- all projects

function All({ ws }: { ws: string }) {
  const list = useLoad(() => api.get<Row[]>("/projects"), []);
  useEffect(() => { pageTitle("Projects · Intelligence"); }, []);
  return (
    <div className="page project-list-page">
      <header className="page-head"><div><h1>Projects</h1>
        <p>Work saved from conversations with <i>Save this</i>: where it stands, your decisions and preferences, and the
          research it started. Ask knows them, so you can ask “what did I decide about…?”.</p></div></header>
      {list.data?.length === 0 && <div className="card"><Empty>Nothing saved yet. In an Ask conversation, <a href={`#/${ws}/ask`}>Save this</a> keeps it here.</Empty></div>}
      <div className="pj-list">
        {(list.data ?? []).map((p) => (
          <a key={p.id} className="card pj-card" href={`#/${p.workspace_id ?? ws}/project/${p.id}`}>
            <span className="muted small">Saved <When at={p.saved_at} /></span>
            <span className="pj-card-title"><h2>{p.title}</h2>{p.kind === "learning" && <span className="pill info">Learning plan</span>}</span>
            <p className="muted">{p.status || p.summary}</p>
            {Number(p.stages) > 0 && <Bar stages={Array.from({ length: Number(p.stages) }, (_, i) =>
              ({ state: i < Number(p.stages_done) ? "done" : "later" }))} />}
            <span className="muted small">{p.stage_now && <>Now: {p.stage_now} · </>}{p.notes} {Number(p.notes) === 1 ? "note" : "notes"}</span>
          </a>))}
      </div>
    </div>
  );
}

// --------------------------------------------------------------------------- one project

const BUILDING = (d?: Row) => (d?.stages ?? []).some((s: Row) => s.build?.state === "building");

function One({ id, ws }: { id: string; ws: string }) {
  const p = useLoad(() => api.get(`/projects/${id}`), [id]);
  const [editing, setEditing] = useState(false);
  const [deeper, setDeeper] = useState(false);
  const [menu, setMenu] = useState(false);
  const { run, busy } = useAction();
  const d = p.data as Row | undefined;
  const lessonOf = lessonInHash();
  usePoll(p.reload, 20000, BUILDING(d));
  useEffect(() => { if (d && !lessonOf) pageTitle(`${d.title} · Projects · Intelligence`); }, [d, lessonOf]);
  if (p.error) return <div className="page narrow"><Empty>That project was deleted or never existed. <a href={`#/${ws}/project`}>All projects</a></Empty></div>;
  if (!d) return <div className="page" aria-busy="true" />;
  if (lessonOf) return <StageLesson d={d} sid={lessonOf} ws={d.workspace_id ?? ws} reload={p.reload} />;

  const home = d.workspace_id ?? ws;
  const parts: Row = d.parts ?? {};
  const stages: Row[] = d.stages ?? [];
  const learning = d.kind === "learning" && stages.length > 0;
  const nowIdx = stages.findIndex((s) => s.state === "now");
  const now = nowIdx >= 0 ? stages[nowIdx] : null;
  const thread = d.thread_open ? d.thread_id : null;
  const lesson = (s: Row) => lessonHref(home, id, s.id);
  const move = (s: Row, state: string, ok: string) => run(() => api.post(`/projects/${id}/stages/${s.id}`, { state }), ok).then(p.reload);
  // Done with a stage: what its lesson taught is kept with it for the next lessons.
  const finish = (s: Row, i: number) => run(() => api.post<Row>(`/projects/${id}/stages/${s.id}/finish`)).then((r) => {
    if (r) { toast(r.finished?.problem ?? `${stageName(s, i)} done`, !!r.finished?.problem); p.reload(); }
  });
  const build = (s: Row) => run(() => api.post(`/projects/${id}/stages/${s.id}/build`), "Research for this stage started").then(p.reload);
  const saveAgain = () => run(() => api.post(`/threads/${d.thread_id}/save`, {})).then((r) => { if (r) { savedToast(r); p.reload(); } });
  const del = () => {
    if (confirm("Delete this project? Its notes fade with it; the conversation and any research stay."))
      run(() => api.del(`/projects/${id}`)).then((r) => { if (r) { toast("Project deleted"); go({ section: "project", id: undefined }); } });
  };

  return (
    <div className="page pj-page">
      <header className="pj-head">
        <div className="pj-head-text">
          <div className="muted small"><a className="muted" href={`#/${ws}/project`}>Projects</a></div>
          <div className="pj-title"><h1>{d.title}</h1>{learning && <span className="pill info">Learning plan</span>}</div>
          <p className="pj-status">{parts.status || d.summary}</p>
          <div className="muted small">{thread ? <>From a conversation of {d.turns} {Number(d.turns) === 1 ? "question" : "questions"} · </> : null}saved <When at={d.saved_at} />
            {d.edited && " · edited by you"}{thread && <> · <a href={`#/${home}/ask/${thread}`}>Open the conversation</a></>}</div>
        </div>
        <div className="page-actions">
          {thread && <button onClick={() => setDeeper(true)}>Dive deeper</button>}
          {thread && <button disabled={busy} onClick={saveAgain} title="Bring the project up to date with the conversation. Your progress stays.">Save again</button>}
          <span className="pj-menu">
            <button className="icon-only" aria-label="More: edit, delete" aria-expanded={menu} onClick={() => setMenu(!menu)}>
              <svg width="18" height="18" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><circle cx="5" cy="12" r="1.8" /><circle cx="12" cy="12" r="1.8" /><circle cx="19" cy="12" r="1.8" /></svg></button>
            {menu && <span className="pj-menu-pop" role="menu">
              <button role="menuitem" onClick={() => { setMenu(false); setEditing(true); }}>Edit title, status and text</button>
              <button role="menuitem" className="bad-text" onClick={() => { setMenu(false); del(); }}>Delete project</button></span>}
          </span>
          {learning && now ? <a className="button primary" href={lesson(now)}>{now.lesson?.turns ? "Continue" : "Start"} the {stageName(now, nowIdx)} lesson →</a>
            : thread && <a className="button primary" href={`#/${home}/ask/${thread}`}>Continue the conversation →</a>}
        </div>
      </header>
      {deeper && thread && <DeeperDialog threadId={thread} onClose={() => setDeeper(false)} onStarted={() => { setDeeper(false); p.reload(); }} />}
      {editing && <Edit d={d} onDone={() => { setEditing(false); p.reload(); }} />}

      <div className="pj-cards">
        {learning && (
          <section className="card pj-card-progress">
            <div className="pj-kicker"><h2>Progress</h2>{stages[0]?.started_at && <span className="muted small">started <When at={stages.find((s) => s.started_at)?.started_at} /></span>}</div>
            <div className="pj-big">{stages.filter((s) => s.state === "done").length} of {stages.length} stages done</div>
            <Bar stages={stages} />
            <div className="pj-bar-labels" style={{ gridTemplateColumns: `repeat(${stages.length}, minmax(0, 1fr))` }}>
              {stages.map((s, i) => <span key={s.id} className={s.state}>{s.title}<br />{s.state === "done" ? "done" : s.state === "now" ? "now" : s.optional ? "optional" : ""}</span>)}
            </div>
          </section>)}
        <section className="card pj-card-next">
          <h2 className="pj-kicker-h">Up next</h2>
          {now && <div className="pj-next-title">{stageName(now, nowIdx)} · {now.title}</div>}
          {parts.next_steps?.length > 0 ? <ul>{parts.next_steps.slice(0, 3).map((x: string, i: number) => <li key={i}>{x}</li>)}</ul>
            : !now && <p className="muted">Nothing planned yet.</p>}
        </section>
        <section className="card pj-card-added">
          <h2 className="pj-kicker-h">Added to your encyclopedia</h2>
          <div className="pj-big-n"><span>{d.added?.claims ?? 0}</span> checked {Number(d.added?.claims) === 1 ? "claim" : "claims"}</div>
          <div className="muted">on {d.added?.pages ?? 0} {Number(d.added?.pages) === 1 ? "page" : "pages"}</div>
          {BUILDING(d) && <div className="pj-building small"><span className="pulse" />More being researched for the plan</div>}
          {Number(d.added?.pages) > 0 && <a className="pj-more" href={`#/${home}/wiki`}>See the pages →</a>}
        </section>
      </div>

      <div className="pj-body">
        <div className="pj-main">
          {learning && (
            <section className="card pj-plan">
              <div className="pj-plan-head"><h2>The plan</h2><span className="muted small">Pages are researched one stage ahead of you</span></div>
              {stages.map((s, i) => <Stage key={s.id} s={s} i={i} stages={stages} ws={home} busy={busy} lesson={lesson(s)}
                onDone={() => finish(s, i)} onMove={(state, ok) => move(s, state, ok)} onBuild={() => build(s)} />)}
            </section>)}
          {d.body_md && <section className="card"><Markdown text={d.body_md} /></section>}
          {(parts.resources?.length > 0 || parts.method?.length > 0) && <Resources parts={parts} />}
          {parts.open_questions?.length > 0 && (
            <section className="card"><h2>Open questions</h2>
              <ul className="pj-list-plain">{parts.open_questions.map((x: string, i: number) => <li key={i}>{x}</li>)}</ul></section>)}
          {parts.background_md && (
            <details className="card pj-bg"><summary><b>How this started</b> <span className="muted">· background from the conversation</span></summary>
              <Markdown text={parts.background_md} /></details>)}
        </div>
        <aside className="pj-side">
          <Notes notes={d.notes} reload={p.reload} />
          <Research runs={d.runs ?? []} />
          {thread && <ConversationCard d={d} ws={home} />}
        </aside>
      </div>
    </div>
  );
}

/** The plan as a bar: one segment per stage. */
function Bar({ stages }: { stages: Row[] }) {
  return (
    <div className="pj-bar" style={{ gridTemplateColumns: `repeat(${stages.length}, minmax(0, 1fr))` }} aria-hidden="true">
      {stages.map((s, i) => <span key={s.id ?? i} className={`${s.state}${s.optional ? " optional" : ""}`} />)}
    </div>
  );
}

// --------------------------------------------------------------------------- a stage

function Stage({ s, i, stages, ws, busy, lesson, onDone, onMove, onBuild }: {
  s: Row; i: number; stages: Row[]; ws: string; busy: boolean; lesson: string;
  onDone: () => void; onMove: (state: string, ok: string) => void; onBuild: () => void;
}) {
  const name = stageName(s, i);
  const prev = stages.slice(0, i).reverse().find((x) => !x.optional);
  const mark = s.state === "done"
    ? <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="3" aria-hidden="true"><path d="M5 12l5 5 9-10" /></svg>
    : (s.label || i + 1);
  return (
    <div className={`pj-stage ${s.state}${s.optional ? " optional" : ""}`}>
      <span className="pj-stage-mark" aria-label={s.state === "done" ? "Done" : s.state === "now" ? "Current stage" : "Later"}>{mark}</span>
      <div className="pj-stage-body">
        <div className="pj-stage-top">
          <span className="pj-stage-title">{s.label ? `${s.label} · ` : ""}{s.title}{s.optional && <span className="muted"> · optional</span>}</span>
          <span className="small pj-stage-when">{s.state === "done" ? <>Done {s.done_at && <When at={s.done_at} />}</> : s.state === "now" ? "You are here" : ""}</span>
        </div>
        {s.content && <div className="pj-stage-content">{s.content}</div>}
        {s.why && s.state === "now" && <div className="muted small">Why it matters: {s.why}</div>}
        {s.learned && <details className="pj-covered"><summary className="small">What the lesson taught</summary><Markdown text={s.learned} /></details>}
        {s.covered && <details className="pj-covered"><summary className="small">What the planning conversation covered</summary><Markdown text={s.covered} /></details>}
        <StagePages s={s} prev={prev ? stageName(prev, stages.indexOf(prev)) : null} ws={ws} busy={busy} onBuild={onBuild} />
        {s.state === "now" && (
          <div className="pj-stage-actions">
            <a className="button primary" href={lesson}>{s.lesson?.turns ? `Continue the lesson · ${s.lesson.turns} ${Number(s.lesson.turns) === 1 ? "question" : "questions"}` : `Start the ${name} lesson`}</a>
            {s.lesson?.turns > 0 && !s.quiz?.stage_quiz
              ? <a className="button" href={`${lesson}/done`} title="Offers a short quiz on the stage first">Mark {name} done</a>
              : <button disabled={busy} onClick={onDone}>Mark {name} done</button>}
            {s.quiz && <QuizLine q={s.quiz} href={lesson} />}
          </div>)}
        {s.state === "later" && <button className="link-button small quiet" disabled={busy} onClick={() => onMove("now", `${name} is now your current stage`)}>Start this stage now</button>}
        {s.state === "done" && <span className="pj-stage-links">
          {s.lesson?.turns > 0 && <a className="small" href={lesson}>Reread the lesson</a>}
          {s.quiz && <QuizLine q={s.quiz} href={lesson} />}
          <button className="link-button small quiet" disabled={busy} onClick={() => onMove("later", `${name} is open again`)}>Not done after all</button></span>}
      </div>
    </div>
  );
}

/** A stage's latest quiz: its score, and how many missed questions no retry has covered. */
function QuizLine({ q, href }: { q: Row; href: string }) {
  return <a className="small pj-quiz" href={href}>Quiz {q.right} of {q.total}{q.count > 1 ? <span className="muted"> · {q.count} quizzes</span> : null}
    {q.to_retry > 0 && <span className="muted"> · {q.to_retry} to retry</span>}</a>;
}

// --------------------------------------------------------------------------- the other parts

function Resources({ parts }: { parts: Row }) {
  return (
    <section className="card pj-resources">
      {parts.resources?.length > 0 && <>
        <div className="pj-plan-head"><h2>Resources</h2><span className="muted small">Suggested in the conversation, not checked</span></div>
        <div className="pj-res-grid">
          {parts.resources.map((r: Row, i: number) => (
            <div key={i} className={`pj-res${r.start_here ? " start" : ""}`}>
              <div className="pj-res-top"><b>{r.title}</b>{r.start_here && <span className="small pj-start">Start here</span>}</div>
              <div className="muted small">{[r.by, r.kind].filter(Boolean).join(" · ")}{r.note && <> · {r.note}</>}</div>
            </div>))}
        </div></>}
      {parts.method?.length > 0 && (
        <div className="pj-method"><b>How you'll study</b>{parts.method.map((m: string, i: number) => <span key={i} className="muted">{m}</span>)}</div>)}
    </section>
  );
}

function Notes({ notes, reload }: { notes: Row[]; reload: () => void }) {
  const { run, busy } = useAction();
  const live = notes.filter((n) => !n.faded_at), faded = notes.filter((n) => n.faded_at);
  const fade = (n: Row, f: boolean) => run(() => api.post(`/notes/${n.id}/fade`, { faded: f }), f ? "Note faded: Ask no longer uses it" : "Note back in use").then(reload);
  const keep = (n: Row) => run(() => api.post(`/notes/${n.id}/keep`), "Kept as your view").then(reload);
  return (
    <section className="card pj-notes">
      <div className="pj-kicker"><h2>Your notes</h2><span className="muted small">Ask uses these everywhere</span></div>
      {live.length === 0 && <p className="muted small">No notes.</p>}
      {live.map((n) => (
        <div key={n.id} className={`pj-note${n.inferred ? " inferred" : ""}`}>
          <span className="pj-note-kind">{n.kind}{n.inferred && " · check this one"}</span>
          <span>{n.text}</span>
          {n.reason && !n.inferred && <span className="muted small">Why: {n.reason}</span>}
          {n.inferred && <span className="muted small">Taken from how you asked something, not something you said. Is it really your view?</span>}
          <span className="pj-note-actions">
            {n.inferred && <button className="small" disabled={busy} onClick={() => keep(n)}>Keep</button>}
            <button className={n.inferred ? "small" : "ghost small"} disabled={busy} onClick={() => fade(n, true)}>Fade</button></span>
        </div>))}
      {faded.length > 0 && <details><summary className="muted small">{faded.length} faded</summary>
        {faded.map((n) => <div key={n.id} className="pj-note faded"><span>{n.text}</span>
          <button className="ghost small" disabled={busy} onClick={() => fade(n, false)}>Bring back</button></div>)}</details>}
    </section>
  );
}

const PURPOSE: Record<string, string> = { check_facts: "Fact check", stage_pages: "Stage pages", deeper: "Dive deeper" };
const STATUS: Record<string, [string, string]> = {
  published: ["good", "Published"], completed: ["good", "Done"], failed: ["bad", "Stopped"], cancelled: ["muted", "Cancelled"],
};

function Research({ runs }: { runs: Row[] }) {
  if (!runs.length) return null;
  return (
    <section className="card pj-research">
      <h2>Research</h2>
      {[...runs].reverse().map((r) => {
        const [tone, label] = STATUS[r.status] ?? ["info", "Running"];
        return (
          <div key={r.id} className="pj-run">
            <div className="pj-run-top"><b>{PURPOSE[r.purpose] ?? "Research"}</b><span className={`pill ${tone}`}>{label}</span></div>
            <span className="small">{r.title.replace(/^Check facts from: /, "")}</span>
            <span className="muted small">{Number(r.claims) > 0 ? `${r.claims} claims · ` : ""}<When at={r.created_at} /> · <a href={`#/${r.workspace_id}/studio/${r.id}`}>{TERMINAL_DONE.has(r.status) ? "report" : "follow it"}</a></span>
          </div>);
      })}
    </section>
  );
}
const TERMINAL_DONE = new Set(["published", "completed", "failed", "cancelled"]);

function ConversationCard({ d, ws }: { d: Row; ws: string }) {
  const [q, setQ] = useState("");
  const send = () => { if (q.trim().length >= 3) startAsk(ws, q.trim(), d.thread_id); };
  return (
    <section className="card pj-convo">
      <div className="pj-kicker"><h2>Planning conversation</h2><a className="small" href={`#/${ws}/ask/${d.thread_id}`}>Open all {d.turns}</a></div>
      <span className="muted small">For changing the plan. Each stage's lesson is a conversation of its own.</span>
      {d.last_question && <div className="pj-bubble">{d.last_question.prompt}</div>}
      {d.last_question && <span className="muted small">asked <When at={d.last_question.created_at} /></span>}
      <form onSubmit={(e) => { e.preventDefault(); send(); }}>
        <label className="field"><span className="small muted">Ask about the plan</span>
          <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="e.g. Should I add a stage on vectors?" /></label>
      </form>
    </section>
  );
}

function Edit({ d, onDone }: { d: Row; onDone: () => void }) {
  const [title, setTitle] = useState(d.title);
  const [status, setStatus] = useState(d.parts?.status ?? "");
  const [body, setBody] = useState(d.body_md ?? "");
  const { run, busy } = useAction();
  const save = () => run(() => api.patch(`/projects/${d.id}`, { title: title.trim(), status, body_md: body }), "Project saved").then((r) => { if (r) onDone(); });
  return (
    <section className="card pj-edit">
      <label className="field"><span className="small muted">Title</span><input value={title} onChange={(e) => setTitle(e.target.value)} /></label>
      <label className="field"><span className="small muted">Where it stands</span><input value={status} onChange={(e) => setStatus(e.target.value)} /></label>
      <label className="field"><span className="small muted">More text (Markdown)</span><textarea rows={8} value={body} onChange={(e) => setBody(e.target.value)} /></label>
      <div className="row-actions"><button className="primary" disabled={busy || title.trim().length < 2} onClick={save}>Save</button>
        <button className="ghost" onClick={onDone}>Cancel</button><span className="muted small">Saving the conversation again keeps your changes.</span></div>
    </section>
  );
}
