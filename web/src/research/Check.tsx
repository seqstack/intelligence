import { useMemo, useState } from "react";
import { api, type Row, TERMINAL } from "../api";
import { FlagForm, FlagTag } from "../challenge";
import { Badge, plain, Tagged, tidyTitle, useAction } from "../ui";
import { clock, LiveText, useElapsed, useLive } from "../live";
import { FanList, type FanRow } from "./FanList";
import { count, GROUPS, listOf, momentOf, numberWord, rainbow, site, type Step, type StoryData, untag, type Verdict, verdictOf } from "./model";
import { Activity, ReplayBar, usePlayhead, wordsOf } from "./Play";
import { Headline, useNarrow } from "./Prism";
import { askLink } from "./Start";

const REASON: Record<string, string> = { unsupported: "for lack of support", contradicted: "because the source says otherwise", source_unavailable: "because the source would not open" };

type State = Verdict | "waiting" | "reading";
const SHORT: Record<State, string> = { held: "Held", narrower: "Narrower", out: "Kept out", open: "Not checked", waiting: "Waiting", reading: "Reading" };

/** Every finding as a line. While the second agent checks them, grey lines wait, coloured ones are being read, and a
    marker is a verdict: solid held as written, hollow held in narrower wording, grey was kept out. */
export function CheckView({ job, story, check, checking, reload }: {
  job: Row; story?: StoryData; check?: StoryData; checking: boolean; reload: () => void;
}) {
  const [pick, setPick] = useState<string | null>(null);
  const [dups, setDups] = useState(false);
  const [how, setHow] = useState(false);
  const { run, busy } = useAction();
  const narrow = useNarrow();
  const elapsed = useElapsed(checking ? check?.t0 : null);
  const play = usePlayhead(Math.max(check?.duration ?? 0, checking ? elapsed : 0, 1)), { t, atEnd, playing } = play;
  const writing = useLive().find((j) => j.id === check?.job.id)?.live?.text as string | undefined;
  const all = job.findings as Row[];
  const unique = useMemo(() => all.filter((f) => !f.duplicate_of), [all]), twins = all.length - unique.length;
  const agents = story?.agents ?? [], several = agents.filter((a) => a.findings > 0).length > 1;
  const owner = useMemo(() => new Map(agents.flatMap((a, i) => a.task_ids.map((x) => [x, i] as const))), [agents]);
  // Findings of one agent (or one kind of source) sit together. What was kept out comes last, once nothing moves any more.
  const part = (f: Row) => several ? owner.get(f.task_id) ?? 0 : ["web", "official", "paper"].indexOf(f.evidence?.[0]?.group ?? "web");
  const list = useMemo(() => {
    const last = (f: Row) => Number(!checking && verdictOf(f) === "out");
    return (dups && !checking ? all : unique).map((f, i) => ({ f, i })).sort((a, b) => last(a.f) - last(b.f) || part(a.f) - part(b.f) || a.i - b.i).map((x) => x.f);
  }, [all, unique, dups, several, owner, checking]);

  // The findings share one rainbow in the order they are listed, so each agent (or kind of source) has its own stretch of it.
  const { place, stretch } = useMemo(() => {
    const lit = list.filter((f) => checking || verdictOf(f) !== "out"), place = new Map<string, number>(), stretch = new Map<number, [number, number]>();
    lit.forEach((f, i) => {
      const k = lit.length > 1 ? i / (lit.length - 1) : 0.9, p = part(f);
      place.set(f.id, k);
      stretch.set(p, [stretch.get(p)?.[0] ?? k, k]);
    });
    return { place, stretch };
  }, [list, several, owner, checking]);
  const tint = (f: Row) => rainbow(place.get(f.id) ?? 1);

  const steps = check?.steps ?? [];
  const past = useMemo(() => (check?.steps ?? []).filter((s) => s.t <= t), [check, t]);
  // What the current batch covers and has opened. A source read for an earlier batch says nothing about this one.
  const { opened, batch } = useMemo(() => {
    const i = past.map((s) => s.kind).lastIndexOf("batch");
    return { batch: i < 0 ? null : new Set(past[i].findings), opened: new Set(past.slice(i + 1).filter((s) => s.kind === "read" && s.key && !s.error).map((s) => s.key)) };
  }, [past]);

  if (!all.length) return <section className="r-plain"><p className="kicker">{tidyTitle(job.title)}</p>
    <Headline text={TERMINAL.has(job.status) ? "This run ended without findings." : "No findings yet."} />
    <p className="muted">{TERMINAL.has(job.status) ? "Its steps and report show what it looked at." : "They appear here as agents hand them over."}</p></section>;

  const underWay = checking || !atEnd; // watching the check, live or again
  const mine = (f: Row) => f.verification?.job_id === check?.job.id;
  const state = (f: Row): State => {
    const v = verdictOf(f);
    if (!underWay || f.duplicate_of) return v;
    if (v !== "open" && (atEnd || !mine(f) || secondsIn(check, f.verification.at) <= t)) return v;
    return (!batch || batch.has(f.id)) && keysOf(f).some((k) => opened.has(k)) ? "reading" : "waiting";
  };
  const states = new Map(all.map((f) => [f.id as string, state(f)]));
  const is = (f: Row) => states.get(f.id)!;

  const n = { held: 0, narrower: 0, out: 0, open: 0, waiting: 0, reading: 0 };
  const why: Record<string, number> = {};
  for (const f of unique) { const v = is(f); n[v]++; if (v === "out") why[f.verification.verdict] = (why[f.verification.verdict] ?? 0) + 1; }
  const reasons = Object.entries(why).sort((a, b) => b[1] - a[1]).map(([k, x]) => [REASON[k] ?? k.replace(/_/g, " "), x] as const);
  const kept = n.held + n.narrower, checked = kept + n.out, total = unique.length;
  const waiting = unique.filter((f) => f.review_status === "staged");

  // The page opened last that belongs to an undecided finding is what is being checked.
  let now: { f: Row; step: Step } | null = null;
  if (underWay) for (let i = past.length - 1; i >= 0 && !now; i--) {
    const step = past[i], f = step.kind === "read" && step.key && !step.error ? list.find((x) => is(x) === "reading" && keysOf(x).includes(step.key!)) : undefined;
    if (f) now = { f, step };
  }
  const solo = check?.agents[0] && momentOf(check.agents[0], check.agents, steps, t);

  const word = (x: number) => (x <= 12 ? numberWord(x).toLowerCase() : String(x));
  const headline = underWay ? `${checked} of ${total} checked.`
    : !checked ? `${numberWord(total)} ${total === 1 ? "finding" : "findings"}, not checked yet.`
      : kept === checked ? (checked === 1 ? "The one finding held." : `All ${word(checked)} findings held.`)
        : `${numberWord(kept)} of ${word(checked)} findings held.`;
  const pace = checking && atEnd && unique.filter((f) => f.verification && mine(f)).length;
  const explain = underWay ? (!checked ? "A second agent is reading the sources again. A line lights up when its source is opened and gets a marker with the verdict."
    : `${[n.held && `${n.held} held as written`, n.narrower && `${n.narrower} held in narrower wording`].filter(Boolean).join(", ") || "None held"}. ${
      n.out ? `${n.out} kept out` : "None kept out"}${checked < total ? " so far" : ""}.${pace && pace >= 8 && checked < total ? ` ${left((elapsed / pace) * (total - checked))}` : ""}`)
    : !checked ? "No independent check has run."
      : ["A second agent went back to the sources.",
        n.held && `${numberWord(n.held)} ${n.held === 1 ? "matches" : "match"} as written, marked solid.`,
        n.narrower && `${numberWord(n.narrower)} ${n.narrower === 1 ? "holds" : "hold"} only in narrower wording, marked hollow.`,
        n.out && `${numberWord(n.out)} ${n.out === 1 ? "was" : "were"} kept out, in grey${reasons.length === 1 ? `, ${reasons[0][0]}` : `: ${listOf(reasons.map(([r, x]) => `${x} ${r}`))}`}.`,
        n.open && `${numberWord(n.open)} ${n.open === 1 ? "was" : "were"} not checked.`].filter(Boolean).join(" ");

  const selKey = pick ?? (narrow ? null : underWay ? now?.f.id ?? null : (waiting[0] ?? list[0])?.id ?? null);
  const sel = list.find((f) => f.id === selKey);
  const rows: FanRow[] = list.map((f) => {
    const v = is(f), idle = v === "waiting", grey = v === "out" || idle, hue = tint(f), c = v === "out" ? "var(--g-dead)" : idle ? "var(--faint)" : hue.line;
    return { key: f.id, color: c, end: v === "held" ? "solid" : idle || v === "reading" ? "none" : "open", dead: v === "out" || idle || v === "reading", dashed: v === "open", live: f.id === now?.f.id && (playing || checking),
      node: <><span className={`claim${grey ? " out" : ""}`}>{untag(v === "narrower" && f.verification.corrected_statement ? f.verification.corrected_statement : f.statement)}</span>
        <span className="src" style={{ color: idle ? "var(--muted)" : v === "out" ? c : hue.text }}>{underWay ? SHORT[v]
          : f.review_status === "staged" && (v !== "open" || job.status === "review_ready") && !f.duplicate_of ? <Badge tone="info">To review</Badge> : v === "out" ? "Kept out" : site(f.evidence?.[0]?.domain) || "No source"}</span></> };
  });
  const detail = sel && <Detail key={`${sel.id}-${is(sel)}`} f={sel} state={is(sel)} underWay={underWay} job={job} by={several ? agents[owner.get(sel.task_id) ?? 0] : undefined} byColor={tint(sel).text}
    reload={() => { if (sel.review_status === "staged") setPick(null); reload(); }} />;
  const from = (k: string) => [...new Set((job.bundles as Row[] ?? []).flatMap((b) => (b[k] ?? []) as string[]).map((q) => q.trim()))];
  const gaps: [string, string][] = [...from("open_questions").map((q): [string, string] => [q, q]),
    ...from("coverage_gaps").map((q): [string, string] => [q, `Fill this gap left by earlier research (${tidyTitle(job.title)}): ${q}`])];
  const foot = underWay && (
    <div className="stage-now check">
      <p className="kicker">{now ? (atEnd ? "Checking now" : `Checking at ${clock(t)}`) : solo?.label ?? "Starting"}</p>
      {now ? <><p className="big clamp">{untag(now.f.statement)}</p>
        <p className="against">against <a href={now.step.url} target="_blank" rel="noreferrer">{now.step.title || now.step.text}</a></p></>
        : <p className="big clamp">{solo?.say || "The check starts in a moment."}</p>}
    </div>);
  const feed = past.slice().reverse(), words = wordsOf(feed), showHow = !!check && (underWay || how);
  return (
    <>
      <FanList rows={rows} label="Findings" cap={18} maxRow={56} minRow={46} prismAt={0.32} listAt={0.585} pick={underWay ? pick : selKey} follow={underWay ? now?.f.id : null}
        onPick={(k) => setPick((narrow || underWay) && k === pick ? null : k)} sheet live={playing || checking} foot={foot} footBelow
        detail={detail} head={(width) => (
          <div className="stage-head" style={{ width }}>
            <p className="kicker one">{tidyTitle(job.title)}</p>
            <Headline text={headline} big={56} width={width} room={120} />
            <p className="explain">{explain}</p>
          </div>)} />
      {showHow && steps.length > 0 && <ReplayBar head={play} live={checking} label="Move through the check" marks={steps.filter((s) => s.kind === "read" || s.kind === "search").map((s) => ({
        key: s.seq, t: s.t, h: s.kind === "search" ? 8 : 14, color: s.error ? "var(--g-dead)" : "var(--muted)" })).concat(unique.filter((f) => f.verification && mine(f)).map((f, i) => ({
        key: -1 - i, t: secondsIn(check, f.verification.at), h: 38, color: verdictOf(f) === "out" ? "var(--g-dead)" : tint(f).line })))} />}
      {underWay && pick && <p className="r-note"><button type="button" className="small" onClick={() => setPick(null)}>Follow the check again</button></p>}
      {!narrow && detail}
      <section className="r-sum" aria-label="About these findings">
        {!underWay && waiting.some((f) => f.verification) && <p><b>{count(waiting.length, "finding waits", "findings wait")} for your decision.</b>{" "}
          <button type="button" className="small" disabled={busy} onClick={() => run(() => api.post(`/jobs/${job.id}/publish-verified`), "Verdicts applied").then(reload)}>
            Decide them all by verdict</button></p>}
        <ul className="r-legend" aria-label="Colours">{several
          ? agents.map((a, i) => <Stretch key={a.id} of={stretch.get(i)} name={a.name} />)
          : GROUPS.slice().reverse().map(([g, l], i) => <Stretch key={g} of={stretch.get(i)} name={l} />)}
          {n.out > 0 && <li style={{ color: "var(--g-dead)" }}>Kept out</li>}</ul>
        {twins > 0 && !underWay && <label className="inline"><input type="checkbox" checked={dups} onChange={(e) => setDups(e.target.checked)} /> Show {count(twins, "near-duplicate")}</label>}
        {check && steps.length > 0 && !checking && <button type="button" className="small" aria-expanded={showHow} onClick={() => { play.toEnd(); setHow(!showHow); }}>{showHow ? "Hide how it was checked" : "See how it was checked"}</button>}
      </section>
      {showHow && check && <Activity steps={feed} color={null} words={words} title="What the verifier did, newest first" wordsTitle="In its own words"
        before={checking && atEnd && writing ? <div className="word"><p className="kicker">Writing now</p><LiveText text={writing} lines={7} /></div>
          : !words.length && <p className="muted">It writes little while it checks. Its reasons are kept with each finding.</p>} />}
      {gaps.length > 0 && !underWay && <Gaps ws={job.workspace_id} gaps={gaps} />}
    </>
  );
}

/** Whose part of the rainbow this is. */
function Stretch({ of, name }: { of?: [number, number]; name: string }) {
  if (!of) return null;
  const at = (x: number) => rainbow(of[0] + (of[1] - of[0]) * x);
  return <li style={{ color: at(0.5).text }}><i style={{ background: `linear-gradient(90deg, ${[0, 0.25, 0.5, 0.75, 1].map((x) => at(x).line).join(", ")})` }} />{name}</li>;
}

const keysOf = (f: Row) => ((f.evidence ?? []) as Row[]).map((e) => e.key as string);
const secondsIn = (check: StoryData | undefined, at: string) => check?.t0 ? (Date.parse(at) - Date.parse(check.t0)) / 1000 : 0;
const left = (s: number) => (s < 90 ? "About a minute to go." : `About ${Math.round(s / 60)} minutes to go.`);

function Gaps({ ws, gaps }: { ws: string; gaps: [string, string][] }) {
  const [all, setAll] = useState(false);
  return (
    <section className="r-gaps" aria-labelledby="r-gaps-h">
      <div><h2 id="r-gaps-h">Still in the dark</h2><p className="muted">Pick one to research it next.</p></div>
      <div><ul>{gaps.slice(0, all ? gaps.length : 4).map(([q, ask]) => <li key={q}><a href={askLink(ws, ask)}>{q}</a></li>)}</ul>
        {gaps.length > 4 && <button type="button" className="ghost small" onClick={() => setAll(!all)}>{all ? "Show fewer" : `Show ${gaps.length - 4} more`}</button>}</div>
    </section>
  );
}

const SAID: Record<string, string> = { supported: "Held as written", partially_supported: "Held in narrower wording", unsupported: "No support in the source",
  contradicted: "Contradicted by the source", source_unavailable: "Source could not be opened" };

function Detail({ f, state, underWay, job, by, byColor, reload }: { f: Row; state: State; underWay: boolean; job: Row; by?: Row; byColor: string; reload: () => void }) {
  const pending = state === "waiting" || state === "reading"; // no verdict yet at the moment shown
  const v = pending ? undefined : f.verification as Row | undefined, verdict = pending ? "open" : verdictOf(f);
  const staged = f.review_status === "staged" && !f.duplicate_of && !underWay;
  const narrower = v?.corrected_statement as string | undefined;
  const [text, setText] = useState<string>(narrower || f.statement);
  const [why, setWhy] = useState<string | null>(null);
  const [flag, setFlag] = useState<Row | null>(f.flag);
  const { run, busy } = useAction();
  const ev = f.evidence as Row[];
  const edited = text !== f.statement;
  const accept = (status: string) => run(() => api.post(`/findings/${f.id}/accept`, { status, statement: edited ? text : null, note: edited ? "edited on review" : "" }),
    "Published as a claim").then((r) => r && reload());
  return (
    <section className="r-detail" aria-label="How we know">
      <div className="d-claim">
        {staged ? <><h2><label htmlFor={`st-${f.id}`}>Wording to publish</label></h2>
          <textarea id={`st-${f.id}`} rows={5} value={text} onChange={(e) => setText(e.target.value)} /></>
          : <><h2>{verdict === "out" ? "Kept out of the wiki" : f.duplicate_of ? "Near-duplicate" : pending ? "The finding as written" : "The finding"}</h2>
            <p className="d-statement"><Tagged text={narrower && verdict === "narrower" ? narrower : f.statement} /></p></>}
        {narrower && narrower !== f.statement && <p className="small muted">First written as: {untag(f.statement)}</p>}
        <p className="small muted">{[by && <b key="b" style={{ color: byColor }}>{by.name}</b>, f.confidence && <span key="c">{f.confidence} confidence</span>]
          .filter(Boolean).map((x, i) => <span key={i}>{i > 0 && ", "}{x}</span>)}</p>
        {f.limitations?.length > 0 && <p className="small muted">Limits: {f.limitations.join("; ")}</p>}
        {f.claim_id && <a className="link-strong" href={`#/${job.workspace_id}/knowledge/${f.claim_id}`}>Open the claim and its history</a>}
      </div>
      <div className="d-source">
        <h2>{ev.length > 1 ? `${numberWord(ev.length)} sources` : "The source"}</h2>
        {ev.map((e, i) => (
          <div key={i} className="d-ev">
            {e.excerpt ? <blockquote>{e.excerpt}</blockquote> : <p className="muted">No quote was saved.</p>}
            <p className="small"><a href={e.url} target="_blank" rel="noreferrer">{e.title || site(e.domain)}</a>{e.title && <span className="muted">, {e.key.startsWith("arxiv:") ? "arxiv.org" : site(e.domain)}</span>}
              {e.locator && <span className="muted">, {e.locator}</span>}{e.relation !== "supports" && <> <Badge tone={e.relation === "challenges" ? "bad" : "muted"}>{e.relation}</Badge></>}</p>
          </div>))}
        {!ev.length && <p className="bad-text">No evidence was given, so it can't be published.</p>}
      </div>
      <div className="d-check">
        <h2>What the checker did</h2>
        {v ? <><p><b>{SAID[v.verdict] ?? v.verdict}.</b> {plain(v.note)}</p>
          {v.retraction_or_withdrawal_found && <p className="bad-text">It found signs of a retraction or withdrawal.</p>}</>
          : <p className="muted">{f.duplicate_of ? "Near-duplicates are not checked again." : state === "reading" ? "It has opened the source and has not decided yet." : state === "waiting" ? "Not reached yet." : "It has not been checked."}</p>}
        {f.review_note && !/^(published automatically|not published:)/.test(f.review_note) && <p className="small muted">Your note: {f.review_note}</p>}
      </div>
      <div className="d-act">
        {underWay && !f.claim_id ? <><h2>Your turn comes after</h2><p className="muted">You can decide on this finding, or challenge it, when the check is done.</p></>
          : staged ? <>
          <h2>Your decision</h2>
          {why === null ? <div className="d-buttons">
            <button type="button" className="good" disabled={busy || !ev.length} onClick={() => accept("reviewed")}>Accept</button>
            <button type="button" disabled={busy || !ev.length} title="Publish with lower trust" onClick={() => accept("provisional")}>Accept as provisional</button>
            <button type="button" disabled={busy} onClick={() => run(() => api.post(`/findings/${f.id}/reject`, { decision: "deferred" })).then((r) => r && reload())}>Decide later</button>
            <button type="button" className="bad" disabled={busy} onClick={() => setWhy("")}>Reject</button>
          </div> : <div className="d-buttons">
            <label htmlFor={`why-${f.id}`} className="small muted">Why reject it? Optional.</label>
            <textarea id={`why-${f.id}`} rows={3} autoFocus value={why} onChange={(e) => setWhy(e.target.value)} />
            <button type="button" className="bad" disabled={busy} onClick={() => run(() => api.post(`/findings/${f.id}/reject`, { note: why })).then((r) => r && reload())}>Reject the finding</button>
            <button type="button" className="ghost" onClick={() => setWhy(null)}>Back</button>
          </div>}
        </> : f.claim_id ? <>
          <h2>Not convinced?</h2>
          {flag ? <p><FlagTag flag={flag} /><br /><span className="small muted">It stays marked until you settle it.</span>{" "}
            {flag.recheck && <a href={`#/${job.workspace_id}/studio/${flag.recheck.id}`}>Watch the re-check</a>}</p>
            : <FlagForm claimId={f.claim_id} compact onDone={(x) => { setFlag(x); reload(); }} />}
        </> : <>
          <h2>Worth another look?</h2>
          <a className="button" href={askLink(job.workspace_id, `Is this true, and what do primary sources say? ${untag(f.statement)}`)}>Research it again</a>
        </>}
      </div>
    </section>
  );
}
