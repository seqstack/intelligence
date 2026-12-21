// A quiz in a stage's lesson (jobs/quiz.py): a card in the lesson, answered in place and kept to look back at.
// Choice, number and formula questions are marked by the server at once; a written answer is marked by Claude. The
// right answer of a question arrives only once it's answered, or the quiz is finished.
import { useMemo, useState } from "react";
import { api, type Row } from "./api";
import { clock, useElapsed } from "./live";
import { reading as readTyped, readsAs } from "./formula";
import { mathHtml, mathInline, tex } from "./math";
import { useAction, When } from "./ui";
import { cents } from "./pages/Ask";

const KIND: Record<string, string> = { choice: "Choice", number: "Number", formula: "Formula", written: "In your words" };
const SCOPE: Record<string, string> = { so_far: "So far", stage: "Whole stage", retry: "Retry" };

const Html = ({ md, inline, className }: { md: string; inline?: boolean; className?: string }) => {
  const html = useMemo(() => (inline ? mathInline : mathHtml)(md ?? ""), [md, inline]);
  return inline ? <span className={className} dangerouslySetInnerHTML={{ __html: html }} />
    : <div className={className} dangerouslySetInnerHTML={{ __html: html }} />;
};

const Mark = ({ result }: { result?: string | null }) =>
  result === "right" ? <span className="quiz-mark right" aria-label="Right">✓</span>
    : result === "partly" ? <span className="quiz-mark partly" aria-label="Partly right">½</span>
    : result === "wrong" ? <span className="quiz-mark wrong" aria-label="Wrong">✗</span>
    : <span className="quiz-mark skipped" aria-label="Not answered">–</span>;

/** What the owner answered, as it reads. */
function given(q: Row): string {
  if (!q.answer) return "not answered";
  if (q.kind === "choice") return (q.answer.choices ?? []).map((i: number) => q.choices[i]).join("; ");
  return q.answer.text ?? "";
}

function GivenMath({ q }: { q: Row }) {
  const text = given(q);
  const t = q.kind === "formula" ? readsAs(text, q.variable || "x", q.plus_c) : q.kind === "number" ? readsAs(text, "") : null;
  if (q.kind === "choice") return <Html md={text} inline />;
  if (t) return <span dangerouslySetInnerHTML={{ __html: tex(t, false) }} />;
  return <span>{text}</span>;
}

export function QuizCard({ z, ws, onChange, onRetry, retryBusy, finishStage }: {
  z: Row; ws: string; onChange: (z: Row) => void; onRetry: (z: Row) => void; retryBusy?: boolean;
  finishStage?: { label: string; busy: boolean; run: () => void } | null;
}) {
  const finished = !!z.finished_at;
  const [open, setOpen] = useState(!finished);
  const act = useAction();
  const qs: Row[] = z.questions ?? [];
  const current = qs.find((q) => !q.result && !finished)?.id;
  const finish = () => act.run(() => api.post<Row>(`/quizzes/${z.id}/finish`)).then((r) => r && onChange(r));
  const hide = () => act.run(() => api.del(`/quizzes/${z.id}`), "Quiz taken out of the lesson").then((r) => r && onChange({ ...z, hidden: true }));

  return (
    <section className={`quiz${finished ? " finished" : ""}`} id={`quiz-${z.id}`} aria-label={`Quiz: ${z.title}`}>
      <header className="quiz-head">
        <span className="quiz-title">Quiz · {z.title}</span>
        <span className="quiz-scope">{SCOPE[z.scope] ?? z.scope}</span>
        {finished
          ? <span className="quiz-score">{z.right} of {z.total}{z.partly ? <span className="muted"> · {z.partly} partly</span> : null}</span>
          : <span className="muted small">{z.answered} of {z.total} answered</span>}
        <span className="quiz-bar" aria-hidden="true">{qs.map((q) => (
          <span key={q.id} className={q.result ?? (q.id === current ? "current" : finished ? "skipped" : "")} />))}</span>
      </header>

      {finished && !open ? (
        <div className="quiz-summary">
          {qs.map((q) => (
            <div key={q.id} className="quiz-row">
              <Mark result={q.result} />
              <Html md={q.prompt} inline className="quiz-row-q" />
              <span className="quiz-row-a small">{q.kind === "written" ? (q.answer ? `“${given(q).length > 70 ? given(q).slice(0, 68).trimEnd() + "…" : given(q)}”` : "not answered")
                : q.result === "right" ? <GivenMath q={q} />
                : <>{q.answer ? <>you: <GivenMath q={q} /> · </> : null}answer: <Html md={q.answer_md} inline /></>}</span>
            </div>))}
        </div>
      ) : qs.map((q) => <Question key={q.id} q={q} ws={ws} current={q.id === current} finished={finished} onChange={onChange} />)}

      <footer className="quiz-foot">
        {finished ? <>
          <span className="muted small"><When at={z.finished_at} />{z.cost_usd > 0 && <> · {cents(z.cost_usd)}</>}</span>
          <span className="quiz-actions">
            <button className="link-button small" onClick={() => setOpen(!open)}>{open ? "Show the summary" : "Show the questions"}</button>
            {z.missed > 0 && !z.retried_by && <button className="small" disabled={retryBusy} onClick={() => onRetry(z)}>
              {retryBusy ? "Writing a retry…" : `Retry the ${z.missed === 1 ? "one" : z.missed} I missed`}</button>}
            {z.retried_by && <a className="small" href={`#quiz-${z.retried_by}`} onClick={(e) => { e.preventDefault(); document.getElementById(`quiz-${z.retried_by}`)?.scrollIntoView({ behavior: "smooth", block: "start" }); }}>See the retry</a>}
            {finishStage && <button className="primary small" disabled={finishStage.busy} onClick={finishStage.run}>{finishStage.busy ? "Finishing…" : finishStage.label}</button>}
            <button className="link-button small quiet" disabled={act.busy} onClick={hide}>Remove</button>
          </span>
        </> : <>
          <span className="muted small">Saved as you go. Leave and come back any time.</span>
          <span className="quiz-actions">
            <button className="small" disabled={act.busy} onClick={finish}
              title="Questions left count as not answered, and their answers are shown">{z.answered ? "Finish the quiz" : "Show the answers"}</button>
          </span>
        </>}
      </footer>
    </section>
  );
}

function Question({ q, ws, current, finished, onChange }: { q: Row; ws: string; current: boolean; finished: boolean; onChange: (z: Row) => void }) {
  const [picked, setPicked] = useState<number[]>([]);
  const [text, setText] = useState("");
  const act = useAction();
  const done = !!q.result || finished;
  const read = q.kind === "formula" ? readTyped(text, q.variable || "x", q.plus_c) : q.kind === "number" ? readTyped(text, "") : null;
  const reading = read && "tex" in read ? read.tex : null;
  const ready = q.kind === "choice" ? picked.length > 0 : q.kind === "written" ? text.trim().length > 0 : !!reading;
  const check = (byClaude = false) => {
    if ((!ready && !byClaude) || act.busy) return;
    act.run(() => api.post<Row>(`/quiz-questions/${q.id}/answer`, q.kind === "choice" ? { choices: picked } : { text, by_claude: byClaude }))
      .then((z) => z && onChange(z));
  };
  const toggle = (i: number) => setPicked((p) => q.multiple ? (p.includes(i) ? p.filter((x) => x !== i) : [...p, i].sort()) : [i]);
  const mine: number[] = q.answer?.choices ?? [];

  return (
    <div className={`quiz-q${current ? " current" : ""}${done ? " done" : ""}`}>
      <div className="quiz-q-head">
        <span className="quiz-kind">{q.n} · {KIND[q.kind]}</span>
        <Html md={q.prompt} className="quiz-prompt" />
      </div>

      {q.kind === "choice" && (
        <div className="quiz-options" role={q.multiple ? "group" : "radiogroup"}>
          {q.choices.map((c: string, i: number) => {
            const right = done && q.correct?.includes(i), chose = done ? mine.includes(i) : picked.includes(i);
            const cls = done ? (right ? "right" : chose ? "wrong" : "") : chose ? "on" : "";
            return (
              <button key={i} className={`quiz-opt ${cls}`} disabled={done || act.busy} onClick={() => toggle(i)}
                role={q.multiple ? "checkbox" : "radio"} aria-checked={chose}>
                <Html md={c} inline />
                {done && chose && <span className="quiz-opt-tag">{right ? "✓ Your answer" : "✗ Your answer"}</span>}
                {done && right && !chose && <span className="quiz-opt-tag">Right answer</span>}
              </button>);
          })}
        </div>)}
      {q.kind === "choice" && !done && (
        <div className="quiz-choice-foot">
          <span className="muted small">{q.multiple ? "Pick all that apply. " : ""}Marked at once, no call to Claude.</span>
          <button className="primary" disabled={!ready || act.busy} onClick={() => check()}>{act.busy ? "Checking…" : "Check"}</button>
        </div>)}

      {(q.kind === "number" || q.kind === "formula") && !done && (
        <div className="quiz-answer-row">
          <div className="quiz-input">
            <input value={text} onChange={(e) => setText(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter") check(); }}
              placeholder={q.kind === "number" ? "e.g. 0.5, 1/3 or pi/2" : `e.g. 2x sin(x) + x^2 cos(x)${q.plus_c ? " + C" : ""}`}
              aria-label={`Your answer to question ${q.n}`} spellCheck={false} autoComplete="off" disabled={act.busy} />
            <div className="quiz-reads">
              <span className="muted small">Reads as</span>
              {reading ? <span dangerouslySetInnerHTML={{ __html: tex(reading, false) }} />
                : <span className="muted small">{text.trim() && read && "error" in read ? <>{read.error}, or{" "}
                    <button className="link-button small" style={{ padding: 0 }} disabled={act.busy} onClick={() => check(true)}
                      title="Claude marks it against the right answer, like a written one (about 1¢)">let Claude mark it</button>.</> : "—"}</span>}
            </div>
          </div>
          <button className="primary" disabled={!ready || act.busy} onClick={() => check()}>{act.busy ? "Checking…" : "Check"}</button>
        </div>)}

      {q.kind === "written" && !done && (
        <div className="quiz-written">
          <textarea value={text} onChange={(e) => setText(e.target.value)} rows={3} placeholder="A sentence or two…"
            aria-label={`Your answer to question ${q.n}`} disabled={act.busy}
            onKeyDown={(e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) check(); }} />
          <div className="quiz-written-foot">
            <span className="muted small">Claude marks this one and says what was missing.</span>
            <button className="primary" disabled={!ready || act.busy} onClick={() => check()}>{act.busy ? "Claude is marking…" : "Check"}</button>
          </div>
        </div>)}

      {(q.kind === "number" || q.kind === "formula") && !done && (
        <span className="muted small">{q.kind === "formula"
          ? `Any form that means the same counts${q.plus_c ? ", with or without + C" : ""}. Marked at once, no call to Claude.`
          : "A fraction or an expression counts too. Marked at once, no call to Claude."}</span>)}

      {done && (q.kind === "number" || q.kind === "formula" || q.kind === "written") && (
        <div className="quiz-result">
          {q.answer && <span className={`quiz-given ${q.result}${q.kind === "written" ? " written" : ""}`}><Mark result={q.result} />{q.kind === "written" ? <span>“{given(q)}”</span> : <GivenMath q={q} />}</span>}
          {q.result !== "right" && <span className="quiz-right"><span className="muted small">{q.kind === "written" ? "A good answer" : "Right answer"}</span><Html md={q.answer_md} inline /></span>}
        </div>)}

      {done && (q.feedback || q.explanation_md || q.claims?.length > 0) && (
        <div className="quiz-explain">
          {q.feedback && <Html md={(q.kind === "written" || q.answer?.by_claude ? "**Claude:** " : "") + q.feedback} />}
          {q.explanation_md && <Html md={q.explanation_md} className="muted" />}
          {q.claims?.length > 0 && (
            <details className="quiz-claims small">
              <summary>Tests {q.claims.length === 1 ? "a checked claim" : `${q.claims.length} checked claims`} from the stage's pages</summary>
              {q.claims.map((c: Row) => (
                <span key={c.claim_id} className="quiz-claim">{c.statement} <a href={`#/${ws}/knowledge/${c.claim_id}`}>How we know</a></span>))}
            </details>)}
        </div>)}
    </div>
  );
}

export function QuizPending({ label, since }: { label: string; since: string }) {
  const secs = useElapsed(since);
  return (
    <section className="quiz pending" aria-busy="true">
      <header className="quiz-head"><span className="pill info"><span className="pulse" />{label}</span>
        {secs >= 1 && <span className="muted small tabular">{clock(secs)}</span>}</header>
      <div className="skeleton"><span /><span /><span /></div>
    </section>
  );
}
