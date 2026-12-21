// A stage's lesson, on the project page (plans/learning-plans.md): its own conversation, which knows the plan in brief,
// what earlier stages taught, your notes and this stage's pages, not the planning conversation. Answers stream, and
// may carry a figure when a picture explains it better.
import { useEffect, useMemo, useRef, useState } from "react";
import { api, ApiError, type Row } from "../api";
import { FigureMarkdown } from "../figures";
import { QuizCard, QuizPending } from "../quiz";
import { mathHtml, mathInline } from "../math";
import { clock, useElapsed } from "../live";
import { Empty, pageTitle, toast, useAction, useLoad, When } from "../ui";
import { cents, Composer, currentEffort, streamText, type Streamed } from "./Ask";
import { markers } from "./conversation";

export const START = "Start the lesson.";
export const stageName = (s: Row, i: number) => `Stage ${s.label || i + 1}`;
export const lessonHref = (ws: string, pid: string, sid: string) => `#/${ws}/project/${pid}/lesson/${sid}`;

/** The lesson a project page's address names, if any: #/ws/project/<id>/lesson/<stage>. */
export function lessonInHash(): string | null {
  const parts = window.location.hash.split("/");
  return parts[4] === "lesson" && parts[5] ? parts[5] : null;
}

/** #/…/lesson/<stage>/done: the plan's Mark done, which offers a quiz on the stage first. */
const doneInHash = () => window.location.hash.split("/")[6] === "done";

const CHIPS: [string, string][] = [
  ["Next part", "Next part, please."],
  ["Another example", "Give me another worked example of the last idea."],
  ["Draw it", "Draw a figure for the last idea."],
];

export function StageLesson({ d, sid, ws, reload }: { d: Row; sid: string; ws: string; reload: () => void }) {
  const stages: Row[] = d.stages ?? [];
  const i = stages.findIndex((s) => s.id === sid);
  const st = stages[i];
  const [tid, setTid] = useState<string | null>(st?.lesson?.id ?? null);
  useEffect(() => { setTid(st?.lesson?.id ?? null); }, [sid, st?.lesson?.id]);
  const thread = useLoad(() => tid ? api.get<Row>(`/threads/${tid}`) : Promise.resolve(null), [tid]);
  const [pending, setPending] = useState<string | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const [live, setLive] = useState<Streamed | null>(null);
  const [landed, setLanded] = useState<string | null>(null);
  const ask = useAction(), act = useAction(), quizAct = useAction();
  const [quizOver, setQuizOver] = useState<Record<string, Row>>({});
  const [quizzing, setQuizzing] = useState<{ label: string; since: string } | null>(null);
  const [offer, setOffer] = useState(doneInHash);
  useEffect(() => {
    setOffer(doneInHash());
    setQuizOver({});
    // The offer shows once: reloading the page doesn't bring it back.
    if (doneInHash()) history.replaceState(null, "", window.location.hash.replace(/\/done$/, ""));
  }, [sid]);
  const name = st ? stageName(st, i) : "";
  useEffect(() => { if (st) pageTitle(`${name} lesson · ${d.title} · Intelligence`); }, [st, name, d.title]);

  const turns: Row[] = (thread.data?.turns ?? []).filter((x: Row) => x.status === "completed");
  // Quizzes as last seen: the thread's, with the newer copy each answer returns.
  const quizzes: Row[] = useMemo(() => {
    const byId = new Map<string, Row>((thread.data?.quizzes ?? []).map((z: Row) => [z.id, z]));
    for (const z of Object.values(quizOver)) byId.set(z.id, z);
    return [...byId.values()].filter((z) => !z.hidden);
  }, [thread.data, quizOver]);
  const feed = useMemo(() => [
    ...turns.map((t) => ({ at: t.created_at as string, turn: t, quiz: null as Row | null })),
    ...quizzes.map((z) => ({ at: z.created_at as string, turn: null as Row | null, quiz: z })),
  ].sort((a, b) => a.at.localeCompare(b.at)), [turns, quizzes]);
  const arrived = !!landed && turns.some((x) => x.job_id === landed);
  useEffect(() => {
    if (!landed) return;
    const clear = () => { setPending(null); setLive(null); setLanded(null); };
    if (arrived) { clear(); return; }
    const timer = setTimeout(clear, 8000);
    return () => clearTimeout(timer);
  }, [landed, arrived]);

  // A new question scrolls to itself, so the answer is read from its start.
  const pendingRef = useRef<HTMLElement>(null);
  useEffect(() => {
    if (pending) pendingRef.current?.scrollIntoView({ behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth", block: "start" });
  }, [pending]);

  const send = async (q: string) => {
    setPending(q);
    setFailed(null);
    setLive({ since: new Date().toISOString(), steps: [], answer_md: "", view_md: "" });
    const effort = await currentEffort();
    const r = await ask.run(async () => {
      const id = tid ?? (await api.post<Row>(`/projects/${d.id}/stages/${sid}/lesson`)).id;
      if (!tid) setTid(id);
      let turn: Row | undefined;
      await api.stream("/ask/stream", { q, thread_id: id, effort }, (e) => {
        if (e.type === "step") setLive((l) => l && { ...l, steps: [...l.steps, e.text] });
        else if (e.type === "text") setLive((l) => l && { ...l, [e.field]: (l[e.field as "answer_md"] ?? "").slice(0, e.at) + e.delta });
        else if (e.type === "done") turn = e.turn;
        else if (e.type === "error") throw new ApiError(e.detail, 409, (e.reasons ?? []).filter((x: string) => x !== e.detail));
      });
      if (!turn) throw new ApiError("The connection closed before the answer finished. It may appear here in a moment.", 0);
      return turn;
    });
    if (!r) { setPending(null); setLive(null); setFailed(q); thread.reload(); return; }
    setLanded(r.job_id);
    thread.reload();
    reload();
  };

  const quizMe = async (scope: "so_far" | "stage" | "retry", from?: Row) => {
    setQuizzing({ label: scope === "retry" ? "Writing fresh questions on what you missed" : scope === "stage" ? `Writing a quiz on all of ${name}` : "Writing a quiz on this lesson so far", since: new Date().toISOString() });
    setOffer(false);
    const effort = await currentEffort();
    const z = await quizAct.run(() => api.post<Row>(`/threads/${tid}/quiz`, { scope, retry_of: from?.id, effort }));
    setQuizzing(null);
    if (!z) return;
    setQuizOver((o) => ({ ...o, [z.id]: z }));
    thread.reload();
    reload();
    requestAnimationFrame(() => document.getElementById(`quiz-${z.id}`)?.scrollIntoView({ behavior: "smooth", block: "start" }));
  };
  const quizChanged = (z: Row) => { setQuizOver((o) => ({ ...o, [z.id]: z })); if (z.finished_at || z.hidden) reload(); };
  // Mark done offers a quiz on the whole stage first, when the lesson has taught something and hasn't had one.
  const markDone = () => (turns.length > 0 && !st?.quiz?.stage_quiz && !quizzes.some((z) => z.scope === "stage")) ? setOffer(true) : finish();

  const finish = async () => {
    setOffer(false);
    const r = await act.run(() => api.post<Row>(`/projects/${d.id}/stages/${sid}/finish`));
    if (!r) return;
    const f = r.finished ?? {};
    toast(f.problem ?? (f.learned ? `${name} done. What this lesson taught is kept for the next stages.` : `${name} done`), !!f.problem);
    reload();
    if (f.current && f.current.id !== sid) window.location.hash = lessonHref(ws, d.id, f.current.id);
  };
  const makeCurrent = () => act.run(() => api.post(`/projects/${d.id}/stages/${sid}`, { state: "now" }), `${name} is now your current stage`).then(reload);

  const sources = useMemo(() => {
    const seen = new Map<string, Row>();
    for (const t of turns) for (const c of t.citations ?? []) if (!seen.has(c.claim_id)) seen.set(c.claim_id, c);
    return [...seen.values()];
  }, [turns]);
  if (!st) return <div className="page narrow"><Empty>That stage isn't in this plan. <a href={`#/${ws}/project/${d.id}`}>Back to the plan</a></Empty></div>;
  const earlier = stages.slice(0, i).filter((s) => s.learned || s.covered);
  const showing = arrived ? null : pending;
  const busy = !!pending || ask.busy || !!quizzing;

  return (
    <div className="page lesson-page">
      <header className="lesson-head">
        <div className="lesson-head-text">
          <div className="muted small"><a className="muted" href={`#/${ws}/project`}>Projects</a> › <a className="muted" href={`#/${ws}/project/${d.id}`}>{d.title}</a> › {name}</div>
          <div className="pj-title"><h1>{name} · {st.title}</h1><span className="pill info">Lesson</span></div>
          {st.content && <p className="lesson-covers">{st.content}</p>}
        </div>
        <div className="page-actions">
          <a className="button" href={`#/${ws}/project/${d.id}`}>← The plan</a>
          {st.state === "now" && <button className="accent-outline" disabled={act.busy || busy} onClick={markDone}
            title="What this lesson taught is kept with the stage for the next lessons, and the next stage becomes current">
            {act.busy ? "Finishing…" : `Mark ${name} done`}</button>}
          {st.state === "later" && <button disabled={act.busy} onClick={makeCurrent}>Make this the current stage</button>}
          {st.state === "done" && <span className="pill good">Done{st.done_at && <> · <When at={st.done_at} /></>}</span>}
        </div>
      </header>

      <div className="lesson-layout">
        <nav className="lesson-stages" aria-label="The plan's stages">
          <span className="lesson-kicker">The plan</span>
          {stages.map((s, k) => (
            <a key={s.id} href={lessonHref(ws, d.id, s.id)} className={`lesson-stage ${s.state}${s.id === sid ? " on" : ""}${s.optional ? " optional" : ""}`}
              aria-current={s.id === sid ? "page" : undefined}>
              <span className="lesson-stage-mark" aria-hidden="true">{s.state === "done"
                ? <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="3.2"><path d="M5 12l5 5 9-10" /></svg>
                : s.label || k + 1}</span>
              <span className="lesson-stage-text">{s.title}
                <span className="muted small">{s.state === "done" ? (s.lesson?.turns ? "Reread the lesson" : "Done")
                  : s.state === "now" ? (s.lesson?.turns ? `${s.lesson.turns} ${Number(s.lesson.turns) === 1 ? "question" : "questions"} so far${s.quiz ? ` · quiz ${s.quiz.right}/${s.quiz.total}` : ""}` : "Current")
                  : s.optional ? "Optional" : ""}</span></span>
            </a>))}
        </nav>

        <section className="lesson-main card" aria-label="Lesson">
          <details className="lesson-knows">
            <summary>This lesson knows: the plan in brief · what earlier stages taught · your notes · {name}'s pages · this lesson so far</summary>
            <p>Not the planning conversation: that stays for changing the plan{d.thread_open && <>, <a href={`#/${ws}/ask/${d.thread_id}`}>open it</a></>}.
              Marked text comes from checked claims; unmarked text is Claude's own explanation, not checked.</p>
          </details>
          <div className="lesson-turns">
            {thread.loading && tid && !turns.length && !pending && <div className="skeleton" aria-busy="true"><span /><span /><span /></div>}
            {!turns.length && !showing && !(thread.loading && tid) && <LessonStart st={st} name={name} busy={busy} onStart={() => send(START)} />}
            {feed.map((x) => x.turn ? <LessonTurn key={x.turn.job_id} turn={x.turn} ws={ws} />
              : <QuizCard key={x.quiz!.id} z={x.quiz!} ws={ws} onChange={quizChanged} retryBusy={!!quizzing}
                  onRetry={(z) => quizMe("retry", z)}
                  finishStage={x.quiz!.scope === "stage" && st.state === "now" ? { label: `Mark ${name} done`, busy: act.busy, run: finish } : null} />)}
            {showing && <LessonPending q={showing} live={live} innerRef={pendingRef} />}
            {quizzing && <QuizPending label={quizzing.label} since={quizzing.since} />}
            {offer && st.state === "now" && !quizzing && (
              <section className="quiz-offer">
                <b>Check {name} before moving on?</b>
                <span className="muted small">A short quiz on the whole stage: five questions, a few minutes. What you get wrong is kept with the stage, and the next stage's lesson starts from it.</span>
                <div className="quiz-offer-actions">
                  <button className="primary" disabled={busy || !turns.length} onClick={() => quizMe("stage")}>Quiz me, then mark it done</button>
                  <button disabled={act.busy} onClick={finish}>{act.busy ? "Finishing…" : "Just mark it done"}</button>
                  <button className="link-button small quiet" onClick={() => setOffer(false)}>Not yet</button>
                </div>
              </section>)}
            {failed && !pending && (
              <p className="muted lesson-failed">“{failed === START ? "Start the lesson" : failed}” wasn't answered.{" "}
                <button className="link-button" onClick={() => send(failed)}>Try again</button></p>)}
          </div>
          {(turns.length > 0 || showing) && (
            <div className="composer-dock lesson-dock">
              {turns.length > 0 && !busy && (
                <div className="suggest">
                  {CHIPS.slice(0, 1).map(([label, q]) => <button key={label} className="chip-btn" onClick={() => send(q)}>{label}</button>)}
                  <button className="chip-btn" onClick={() => quizMe("so_far")} title="A quiz card on what this lesson has taught so far, marked as you answer">Quiz me so far</button>
                  {CHIPS.slice(1).map(([label, q]) => <button key={label} className="chip-btn" onClick={() => send(q)}>{label}</button>)}
                </div>)}
              <Composer onAsk={send} busy={busy} placeholder={`Ask about ${name}, or answer…`} minLength={1}
                note={`This lesson's ${turns.length} ${turns.length === 1 ? "question" : "questions"}, not the planning conversation`} />
            </div>)}
        </section>

        <aside className="lesson-side">
          <section className="card">
            <h2>{name}'s pages</h2>
            <StagePages s={st} ws={ws} />
            <span className="muted small">The lesson teaches from these pages and marks what comes from them.</span>
          </section>
          {sources.length > 0 && (
            <section className="card">
              <h2>Checked claims in this lesson</h2>
              {sources.map((c) => (
                <div key={c.claim_id} className="lesson-src"><span>{c.statement}</span>
                  <a className="small" href={`#/${ws}/knowledge/${c.claim_id}`}>How we know</a></div>))}
            </section>)}
          {earlier.length > 0 && (
            <section className="card">
              <h2>Earlier stages</h2>
              {earlier.map((s) => (
                <div key={s.id} className="lesson-earlier">
                  <b>{stageName(s, stages.indexOf(s))} · {s.title}</b>
                  <span className="muted small">{s.learned || s.covered}</span>
                  {s.lesson?.turns > 0 && <a className="small" href={lessonHref(ws, d.id, s.id)}>Reread the lesson</a>}
                </div>))}
            </section>)}
        </aside>
      </div>
    </div>
  );
}

function LessonStart({ st, name, busy, onStart }: { st: Row; name: string; busy: boolean; onStart: () => void }) {
  const building = st.build?.state === "building";
  return (
    <div className="lesson-start">
      <h2>{st.state === "done" ? `${name} is done` : `Ready for ${name}`}</h2>
      {st.why && <p className="muted">Why it matters: {st.why}</p>}
      <p className="muted small">{building
        ? "Its pages are still being researched. The lesson can start now: it teaches from what is there already, and the rest is Claude's own explanation, unmarked."
        : "Claude teaches it in parts, with worked examples and short exercises, and draws a figure when a picture helps."}</p>
      <button className="primary" disabled={busy} onClick={onStart}>Start the lesson</button>
    </div>
  );
}

function answerHtml(turn: Row, ws: string) {
  return (md: string) => markers(mathHtml(md), turn, ws);
}

function LessonTurn({ turn, ws }: { turn: Row; ws: string }) {
  const html = useMemo(() => answerHtml(turn, ws), [turn, ws]);
  return (
    <article className="lesson-turn" aria-label={turn.question}>
      {turn.question !== START && <p className="lesson-q">{turn.question}</p>}
      <FigureMarkdown md={turn.answer_md} html={html} inline={mathInline} className="lesson-answer" />
      <div className="lesson-meta muted small">
        {turn.citations?.length > 0 ? `${turn.citations.length} checked ${turn.citations.length === 1 ? "claim" : "claims"}` : "Claude's own explanation, no checked claims"}
        {" · "}<When at={turn.created_at} />{turn.cost_usd != null && <> · {cents(turn.cost_usd)}</>}
      </div>
    </article>
  );
}

/** A lesson answer as it streams: formulas are typeset once their closing delimiter has arrived. */
const streamMath = (md: string) => mathHtml(streamText(md));

function LessonPending({ q, live, innerRef }: { q: string; live: Streamed | null; innerRef: React.Ref<HTMLElement> }) {
  const secs = useElapsed(live?.since);
  const steps = live?.steps ?? [];
  const md = live?.answer_md ?? "";
  return (
    <article className="lesson-turn pending" aria-busy="true" ref={innerRef}>
      {q !== START && <p className="lesson-q">{q}</p>}
      <div className="turn-pill"><span className="pill info"><span className="pulse" />{md ? "Writing" : steps[steps.length - 1] ?? "Preparing the lesson"}</span>
        {secs >= 1 && <span className="muted small tabular">{clock(secs)}</span>}</div>
      {md ? <FigureMarkdown md={md} html={streamMath} inline={mathInline} streaming className="lesson-answer" />
        : <div className="skeleton"><span /><span /><span /></div>}
    </article>
  );
}

/** A stage's encyclopedia pages, and how their research stands. */
export function StagePages({ s, ws, prev, busy, onBuild }: { s: Row; ws: string; prev?: string | null; busy?: boolean; onBuild?: () => void }) {
  const b = s.build;
  const links = (s.pages ?? []).map((p: Row) => <a key={p.id} className="pj-page-chip" href={`#/${p.workspace_id ?? ws}/wiki/${p.id}`}>{p.title}</a>);
  const watch = b && <a className="small" href={`#/${ws}/studio/${b.job_id}`}>{b.state === "building" ? "follow it" : "the research"}</a>;
  return (
    <div className="pj-pages small">
      {b?.state === "ready" && <><span className="pill good">Pages ready</span>{links}{watch}</>}
      {b?.state === "building" && <><span className="pill info"><span className="pulse" />Pages being built</span>
        <span className="muted">research started <When at={b.started_at} />{s.state === "later" ? ", one stage ahead" : ""} · {watch}</span>{links.length > 0 && <><span className="muted">Already there:</span>{links}</>}</>}
      {b?.state === "failed" && <><span className="pill bad">Research stopped</span><span className="muted">{b.reason}</span>
        {onBuild && <button className="link-button" disabled={busy} onClick={onBuild}>Try again</button>}</>}
      {!b && <>
        {links.length > 0 && <><span className="muted">Already there:</span>{links}</>}
        {s.state === "later" && !s.optional && prev
          ? <span className="muted">Pages are built when you start {prev}</span>
          : onBuild ? <button className="link-button" disabled={busy} onClick={onBuild}>Build the pages for this stage</button>
          : links.length === 0 && <span className="muted">No pages yet</span>}
      </>}
    </div>
  );
}
