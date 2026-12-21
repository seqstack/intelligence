import { useState, type ReactNode } from "react";
import { api, type Row } from "../api";
import { Markdown, useAction } from "../ui";
import { Compare, WasNow } from "./Compare";
import { caseName, RunReport, TestReports } from "./Reports";
import { Strip } from "./Strip";

const tests = (n: number) => `${n} ${n === 1 ? "test" : "tests"}`;
const day = (at: string) => new Date(at).toLocaleDateString(undefined, { day: "numeric", month: "long" });

/** The open decision on a skill: the question, what changes, the test, and the choice. */
export function Decision({ d, skill, reload, onDecided }: { d: Row; skill: Row; reload: () => void; onDecided: (said: string) => void }) {
  const names = { old: d.base ? `Version ${d.base.version}` : "Without it", new: `Version ${d.version.version}` };
  return (
    <>
      <header className="sk-head">
        <h1>{d.base ? `Replace version\u00a0${d.base.version} with version\u00a0${d.version.version}?` : "Start using this skill?"}</h1>
        <p>{(d.base ? d.lead : (d.version.description as string).split(/(?<=[.!?])\s+(?=[A-Z])/).slice(0, 2).join(" ")) || `Proposed on ${day(d.version.created_at)}.`}</p>
      </header>
      {d.base ? <WhatChanges d={d} skill={skill} names={names} /> : <WhatItDoes v={d.version} />}
      <div className="card sk-decide">
        <Test d={d} skill={skill} names={names} reload={reload} />
        {d.auto ? <TestDecides d={d} names={names} onDecided={onDecided} /> : <Choice d={d} names={names} onDecided={onDecided} />}
      </div>
    </>
  );
}

function WhatItDoes({ v }: { v: Row }) {
  if (!v.applicability && !v.exclusions) return null;
  return (
    <section className="card sk-what"><h2 className="sr-only">What it is for</h2>
      {v.applicability && <div><h3>Use it when</h3><Markdown text={v.applicability} /></div>}
      {v.exclusions && <div><h3>Don't use it when</h3><Markdown text={v.exclusions} /></div>}
    </section>
  );
}

// --------------------------------------------------------------------------- what changes

function WhatChanges({ d, skill, names }: { d: Row; skill: Row; names: { old: string; new: string } }) {
  const r = d.reports, n = d.changes.length, rules = d.changes.some((c: Row) => c.rule);
  // Start with the reports when only the layout moved, and with the rules when a result could change.
  const [picked, setPicked] = useState<"report" | "rules" | null>(null);
  const view = !r ? "rules" : !n ? "report" : picked ?? (r.moved && !rules ? "report" : "rules");
  const [full, setFull] = useState(false);
  const run = r && !r.real && skill.executions.find((e: Row) => e.id === r.execution_id);
  if (!r && !n) return null;
  return (
    <section className="card sk-change" aria-labelledby="sk-change">
      <div className="sk-change-head">
        <h2 id="sk-change">What changes</h2>
        {r && n > 0 && (
          <div className="segmented" role="group" aria-label="Show">
            <button className={view === "report" ? "on" : ""} aria-pressed={view === "report"} onClick={() => setPicked("report")}>The report</button>
            <button className={view === "rules" ? "on" : ""} aria-pressed={view === "rules"} onClick={() => setPicked("rules")}>The instructions ({n})</button>
          </div>)}
      </div>
      {view === "rules" ? <WasNow changes={d.changes} oldName={names.old} newName={names.new} /> : <>
        <Compare data={r} oldName={names.old} newName={names.new} />
        <p className="sk-source">{r.real ? `Both reports are from the test "${caseName(r.about)}".`
          : `From a run on ${day(r.at)}. ${names.new} shows ${names.old.toLowerCase()}'s findings in its own layout until the test has run.`}
          {" "}{(r.real || run) && <button className="link-button" onClick={() => setFull(true)}>{r.real ? "Open both reports" : "Open the full report"}</button>}</p></>}
      {full && (r.real ? <TestReports runId={d.test.run_id} caseId={r.case_id} names={names} onClose={() => setFull(false)} />
        : run && <RunReport run={run} onClose={() => setFull(false)} />)}
    </section>
  );
}

// --------------------------------------------------------------------------- the test

/** How the finished test reads, in one place: the heading, the choice and the prefilled reason all use it. */
export function outcome(d: Row) {
  const cs = d.test.cases as Row[];
  const lost = cs.filter((c) => c.old && c.new === false), gained = cs.filter((c) => c.old === false && c.new);
  const neither = cs.filter((c) => c.old === false && c.new === false);
  return { total: cs.length, passed: cs.filter((c) => c.new).length, lost, gained, neither, must: cs.filter((c) => c.critical && c.new === false), ok: d.gate.ok as boolean };
}

function Test({ d, skill, names, reload }: { d: Row; skill: Row; names: { old: string; new: string }; reload: () => void }) {
  const { run, busy } = useAction();
  const [open, setOpen] = useState<string | null>(null);
  const t = d.test, cs = t.cases as Row[], total = cs.length;
  const done = cs.filter((c) => c.old !== null && c.new !== null).length;
  const live = t.state === "running" || t.state === "cancel_requested";
  const waiting = t.state === "queued" || t.state === "paused";
  const over = t.state === "done", o = outcome(d);
  const old = !over || !t.against_version ? over && t.against === null ? "Without it" : names.old : `Version ${t.against_version}`;
  const elsewhere = over && d.base && t.against !== d.base.id;
  const start = () => run(() => api.post(`/skill-versions/${d.version.id}/evaluate`, { trials: 1 })).then((r) => r && reload());
  const stop = () => run(() => api.post(`/jobs/${t.job.id}/cancel`)).then(reload);

  let head: string, text: ReactNode;
  if (!total) [head, text] = ["There are no tests yet", "An agent can write some. It sees what the skill is for, not its instructions."];
  else if (live) [head, text] = t.state === "cancel_requested" ? ["Stopping the test", "It ends after the current step."]
    : [`${done} of ${total} tests done`, d.auto ? "You can leave this page. The result decides by itself." : "You can leave this page. Today shows the result when it is done."];
  else if (t.state === "paused") [head, text] = [done ? `Paused after ${done} of ${total}` : "Paused",
    `The usage limit is reached. It continues by itself${t.job.run_after ? ` at ${new Date(t.job.run_after).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}` : ""}.`];
  else if (t.state === "queued") [head, text] = ["The test is next in line", "It starts as soon as an agent is free."];
  else if (!over) [head, text] = [d.base ? `Is version ${d.version.version} at least as good?` : "Does the skill help?",
    `${d.base ? `Both versions do the same ${tests(total)}.` : `Claude does the same ${tests(total)} with and without the skill.`}${t.minutes ? ` That takes about ${t.minutes} ${t.minutes === 1 ? "minute" : "minutes"}.` : ""}`];
  else if (!o.ok) [head, text] = [o.must.length ? `${names.new} failed ${o.must.length === 1 ? "a test" : tests(o.must.length)} it has to pass` : `${names.new} can't be approved yet`,
    o.must.length ? o.must.map((c) => caseName(c.name)).join(". ") + "." : d.gate.reasons.join(". ") + "."];
  else if (o.lost.length) [head, text] = [`${names.new} passed, but lost ${tests(o.lost.length)}`, `${old} passes ${o.lost.length === 1 ? "it" : "them"}. ${names.new} passed every test it has to pass.`];
  else [head, text] = [`${names.new} passed, and lost nothing`, `Everything ${old === "Without it" ? "Claude gets right alone" : `${old.toLowerCase()} gets right`}, it gets right too.`];

  const must = cs.filter((c) => c.critical).length;
  const now = live ? cs.findIndex((c) => c.old === null || c.new === null) : -1;
  const strip = (k: "old" | "new", name: string) => <Strip name={name} k={k} cases={cs} must={must} now={now} over={over} />;
  const list = (title: string, rows: Row[]) => rows.length > 0 && (
    <div><dt>{title}</dt><dd>{rows.map((c) => <button key={c.id} className="link-button" onClick={() => setOpen(c.id)}>{caseName(c.name)}</button>)}</dd></div>);

  return (
    <section className="sk-test" aria-labelledby="sk-test">
      <div className="sk-test-head">
        <div aria-live="polite"><h2 id="sk-test">{head}</h2><p>{text}</p></div>
        {!total ? <button className="primary big" disabled={busy} onClick={() => run(() => api.post(`/skills/${skill.id}/generate-cases`, { version_id: d.version.id }), "An agent is writing tests").then(reload)}>Write tests</button>
          : live || waiting ? <button className="big" disabled={busy || t.state === "cancel_requested"} onClick={stop}>{t.state === "cancel_requested" ? "Stopping…" : "Stop"}</button>
          : over ? <button className={elsewhere ? "primary big" : "big"} disabled={busy} onClick={start}>Test again</button>
          : <button className="primary big" disabled={busy} onClick={start}>Run the test</button>}
      </div>
      {t.error && !live && !waiting && !over && <p className="sk-note bad-text" role="status">The last test did not finish: {t.error}</p>}
      {elsewhere && <p className="sk-note warn-text">This test compared it with {old.toLowerCase() === "without it" ? "Claude without the skill" : old.toLowerCase()}, not with {names.old.toLowerCase()}.</p>}
      {over && t.untested > 0 && <p className="sk-note">{tests(t.untested)} {t.untested === 1 ? "was" : "were"} added since and {t.untested === 1 ? "is" : "are"} not in this result.</p>}
      {total > 0 && (
        <div className="strips">
          {strip("old", old)}{strip("new", names.new)}
          {must > 0 && <div className="strip caps" aria-hidden={false}><span className="who" /><div className="ticks">
            <span style={{ flexGrow: must }}>{must} {must === 1 ? "has" : "have"} to pass</span>{total > must && <span style={{ flexGrow: total - must }}>{total - must} more</span>}</div><span className="score" /></div>}
        </div>)}
      {over && <dl className="diffs">
        {list(`Only ${old === "Without it" ? "without it" : old.toLowerCase()} passes`, o.lost)}
        {list(`Only ${names.new.toLowerCase()} passes`, o.gained)}
        {list("Neither passes", o.neither)}</dl>}
      {open && <TestReports runId={t.run_id} caseId={open} names={{ old, new: names.new }} onClose={() => setOpen(null)} />}
    </section>
  );
}

// --------------------------------------------------------------------------- the test decides

/** Automatic skills: no approval. The version is used if it passes every test it has to pass and does at least as
 *  well as what it would replace; otherwise it is set aside. The rule is shown, so nothing is hidden. */
function TestDecides({ d, names, onDecided }: { d: Row; names: { old: string; new: string }; onDecided: (said: string) => void }) {
  const { run, busy } = useAction();
  const over = d.test.state === "done", now = names.new.toLowerCase();
  return (
    <section className="sk-choice" aria-labelledby="sk-choice">
      <h2 id="sk-choice">The test decides</h2>
      <p>{names.new} is used {d.base ? `instead of ${names.old.toLowerCase()} ` : ""}if it passes every test it has to pass and
        at least as many tests as {d.base ? names.old.toLowerCase() : "Claude without it"}. Otherwise it is set aside{d.base ? ` and ${names.old.toLowerCase()} stays` : ""}. Either way the reason is kept in the history.</p>
      {over && <button className="primary big block" disabled={busy} onClick={() =>
        run(() => api.post(`/skill-versions/${d.version.id}/auto-decide`)).then((r) => r && onDecided(r.outcome === "live"
          ? `${names.new} is in use.${d.base ? ` ${names.old} is kept under Details.` : ""}` : `${names.new} was set aside: ${r.rationale}`))}>
        Use the result for {now}</button>}
    </section>
  );
}

// --------------------------------------------------------------------------- the choice

type Pick = "approve" | "defer" | "reject";

function Choice({ d, names, onDecided }: { d: Row; names: { old: string; new: string }; onDecided: (said: string) => void }) {
  const { run, busy } = useAction();
  const [pick, setPick] = useState<Pick | null>(null);
  const [why, setWhy] = useState("");
  const o = outcome(d), over = d.test.state === "done", now = names.new.toLowerCase(), was = names.old.toLowerCase();
  const stays = d.base ? `${names.old} stays in use` : "The skill is not used";
  const approve = d.base ? `Approve ${now}` : "Start using it";
  const reason: Record<Pick, string> = {
    approve: `Passed ${o.passed} of ${tests(o.total)}${o.lost.length ? `, lost ${o.lost.length}` : " and lost nothing"}.`,
    defer: over ? "I want to look at it again later." : "Not tested yet.",
    reject: over && !o.ok ? "It failed a test it has to pass." : d.base ? `${names.old} is good enough.` : "I don't need this skill.",
  };
  const about: Record<Pick, string> = {
    approve: d.base ? `${names.new} is used from the next run. You can go back to ${was} at any time.` : "You can run it from then on.",
    defer: `${stays}. The question leaves Today and waits here.`,
    reject: `${stays}, and ${now} is closed.`,
  };
  const said: Record<Pick, string> = {
    approve: `${names.new} is in use.${d.base ? ` ${names.old} is kept under Details.` : ""}`,
    defer: `${stays}. ${names.new} waits until you decide.`, reject: `${names.new} is rejected. ${stays}.`,
  };
  const verb: Record<Pick, string> = { approve, defer: "Not now", reject: `Reject ${now}` };
  const choose = (p: Pick) => { setPick(p); setWhy(reason[p]); };
  // A choice that was open when a new test started may no longer be allowed.
  const asking = pick && !(pick === "approve" && !o.ok) ? pick : null;
  return (
    <section className="sk-choice" aria-labelledby="sk-choice">
      <h2 id="sk-choice">Your choice</h2>
      {asking ? (
        <form onSubmit={(e) => {
          e.preventDefault();
          run(() => api.post(`/skill-versions/${d.version.id}/review`, { decision: asking, rationale: why.trim() })).then((r) => r && onDecided(said[asking]));
        }}>
          <p>{about[asking]}</p>
          <label htmlFor="sk-why">Reason, kept in the history</label>
          <textarea id="sk-why" rows={2} autoFocus value={why} onChange={(e) => setWhy(e.target.value)} />
          <div className="row"><button type="submit" className={asking === "reject" ? "bad big" : "primary big"} disabled={busy || !why.trim()}>{verb[asking]}</button>
            <button type="button" className="big" disabled={busy} onClick={() => setPick(null)}>Back</button></div>
        </form>
      ) : <>
        <p>{over ? o.ok ? o.lost.length ? "You can approve it. Look at what it lost first." : `The test supports ${now}.` : `Approve stays locked. Rejecting keeps ${d.base ? `${was} as it is` : "things as they are"}.`
          : "You can approve once the test has passed."}</p>
        <button className={`big block${o.ok ? " primary" : " locked"}`} disabled={!o.ok} onClick={() => choose("approve")}>
          {!o.ok && <svg aria-hidden="true" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><rect x="5" y="11" width="14" height="9" rx="2" /><path d="M8 11V8a4 4 0 0 1 8 0v3" /></svg>}
          {approve}</button>
        <div className="pair"><button className="big" onClick={() => choose("defer")}>Not now</button><button className="big bad" onClick={() => choose("reject")}>Reject</button></div>
      </>}
    </section>
  );
}
