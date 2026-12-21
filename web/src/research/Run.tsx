import { useMemo, useState } from "react";
import type { Row } from "../api";
import { clock, LiveText, useElapsed, useLive } from "../live";
import { tidyTitle } from "../ui";
import { AgentStage } from "./Agents";
import { FanList, type FanRow } from "./FanList";
import { agentColor, cost, count, GROUPS, groupColor, momentOf, numberWord, pagesOf, type Step, type StoryData } from "./model";
import { Activity, ReplayBar, usePlayhead, wordsOf } from "./Play";
import { Notes, useNotes } from "./Notes";
import { Headline, useNarrow } from "./Prism";

export function RunView({ job, story, reload, onWriting }: { job: Row; story: StoryData; reload: () => void; onWriting: (on: boolean) => void }) {
  const live = ["running", "cancel_requested"].includes(job.status);
  const elapsed = useElapsed(live ? story.t0 : null);
  const end = Math.max(story.duration, live ? elapsed : 0, 1);
  const play = usePlayhead(end), { t, atEnd, playing } = play;
  const [pick, setPick] = useState<string | null>(null);
  const [full, setFull] = useState(false);
  const narrow = useNarrow();
  const now = useLive().find((j) => j.id === job.id);
  const { agents, steps } = story;
  const several = agents.length > 1;
  const moving = (live && atEnd) || playing;
  const notes = useNotes({ job, notes: story.notes ?? [], t, atEnd, live: moving, reload, onWriting });

  const byAgent = useMemo(() => {
    const m = new Map<string, Step[]>();
    for (const s of steps) m.set(s.agent, [...(m.get(s.agent) ?? []), s]);
    return m;
  }, [steps]);
  const moments = agents.map((a) => momentOf(a, agents, byAgent.get(a.id) ?? [], t));
  const past = useMemo(() => steps.filter((s) => s.t <= t), [steps, t]);
  const color = (id: string) => agentColor(agents.findIndex((a) => a.id === id), agents.length);
  const choose = (k: string) => setPick(pick === k ? null : k);

  const title = tidyTitle(job.title).replace(/^(Verify|Article|Banner|Ask|Re-check): */, ""), whole = (job.prompt ?? "").trim();
  const begun = moments.filter((m) => m.begun).length, busy = moments.filter((m) => m.busy).length;
  const done = moments.filter((m) => m.done).length;
  const kicker = !steps.length ? (job.status === "queued" ? "Waiting for its turn" : live ? "Starting" : "Nothing was recorded")
    : several ? `${numberWord(begun)} ${begun === 1 ? "agent" : "agents"}${busy ? `, ${busy} busy${live && atEnd ? " right now" : ""}` : done === begun ? ", all finished" : ""}`
      : `${agents[0]?.name ?? story.agent}${live && atEnd ? ", working now" : ""}`;
  const head = (width: number | undefined) => (
    <div className="stage-head" style={{ width }}>
      <p className="kicker">{kicker}</p>
      <Headline text={title} width={width} />
      {whole.length > title.length + 8 && <details className="r-full" open={full} onToggle={(e) => setFull(e.currentTarget.open)}>
        <summary>{full ? "Hide the full request" : "Read the full request"}</summary><div>{whole}</div></details>}
    </div>
  );

  const pages = useMemo(() => pagesOf(past), [past]);
  const rows: FanRow[] = useMemo(() => {
    const order = ["web", "official", "paper", "dead"];
    return [...pages].sort((a, b) => order.indexOf(a.dead ? "dead" : a.group) - order.indexOf(b.dead ? "dead" : b.group) || a.t - b.t).map((p) => ({
      key: p.key, color: p.dead ? "var(--g-dead)" : groupColor(p.group), end: "none", dead: p.dead, dashed: p.dead, live: false,
      node: <><b style={{ color: p.dead ? "var(--g-dead)" : groupColor(p.group) }}>{p.host}</b><span className="tail">{p.dead ? "could not be opened" : p.tail}</span><span className="mono">{clock(p.t)}</span></>,
    }));
  }, [pages]);
  const last = past[past.length - 1];
  const reading = last?.kind === "read" ? last.key ?? last.url ?? null : null;
  for (const r of rows) r.live = moving && r.key === reading;
  const page = pages.find((p) => p.key === pick);

  const solo = agents[0] && moments[0];
  const doing = several ? null : page ? (
    <div className="stage-now"><p className="kicker">{page.dead ? "Could not be opened" : `Opened at ${clock(page.t)}`}</p>
      <p className="big clamp"><a href={page.url} target="_blank" rel="noreferrer">{page.title || page.host}</a></p>
      {page.title && <p className="muted">{page.host}</p>}
      {page.ask && <p className="muted clamp">Looking for: {page.ask}</p>}</div>
  ) : solo && steps.length ? (
    <div className="stage-now"><p className="kicker">{atEnd && !live ? solo.label : atEnd ? `${solo.label} now` : `${solo.label} at ${clock(t)}`}</p>
      <p className="big clamp">{solo.say || agents[0].brief}</p></div>
  ) : null;
  const foot = notes.any ? <div className="foot-two"><Notes job={job} state={notes} who={several ? "Lead" : (agents[0]?.name ?? story.agent).toLowerCase()} several={several} />{doing}</div>
    : several ? busy > 0 && <p className="stage-count"><b>{busy}</b> working, <b>{done}</b> finished</p> : doing;

  const feed = past.filter((s) => !several || pick === null || s.agent === pick).slice().reverse();
  const words = wordsOf(feed), writing = live && atEnd ? now?.live?.text as string | undefined : undefined;
  const plan = story.plans.filter((p) => p.t <= t).pop();
  const c = { searches: past.filter((s) => s.kind === "search").length, reads: past.filter((s) => s.kind === "read").length,
    failed: past.filter((s) => s.kind === "read" && s.error).length };
  const who = several && pick ? agents.find((a) => a.id === pick)?.name : null;
  const staged = several || story.counts.reads > 0 || (live && ["research", "maintenance", "verification", "recheck"].includes(job.kind)) || job.status === "queued";

  return (
    <>
      {several ? (
        <AgentStage agents={agents} moments={moments} steps={byAgent} t={t} end={end} pick={pick} onPick={choose} live={moving} head={head} foot={foot}
          beams={notes.beams} flash={notes.flash} notes={notes.shown} />
      ) : staged ? (
        <FanList rows={rows} label="Pages opened" cap={32} maxRow={40} minRow={24} prismAt={0.4} listAt={0.655} pick={pick} onPick={choose}
          follow={moving ? reading : null} live={moving} head={head} foot={foot} beams={notes.beams} flash={notes.flash}
          empty={<p className="muted">{live || job.status === "queued" ? "Every agent it starts, or every page it opens, becomes a line here." : "It opened no pages."}</p>} />
      ) : <section className="r-plain">{head(undefined)}{foot}</section>}

      {steps.length > 0 && <>
        <ReplayBar head={play} live={live} label="Move through the run" marks={steps.filter((s) => s.kind === "search" || s.kind === "read" || s.kind === "owner").map((s) => ({
          key: s.seq, t: s.t, h: s.kind === "owner" ? 42 : s.kind === "search" ? 12 : 26,
          color: s.kind === "owner" ? "var(--text)" : s.error ? "var(--g-dead)" : several ? color(s.agent) : s.kind === "search" ? "var(--muted)" : groupColor(s.group) }))} />

        <section className="r-sum" aria-label="Totals">
          <p>{[count(c.searches, "web search", "web searches"), `${count(c.reads, "page")} opened`, c.failed ? `${c.failed} out of reach` : "",
            cost(job.notional_cost_usd) && `${cost(job.notional_cost_usd)}${live ? " so far" : ""}`].filter(Boolean).join(", ")}</p>
          {!several && rows.length > 0 && <ul className="r-legend" aria-label="Colours">{GROUPS.map(([g, l]) => <li key={g} style={{ color: groupColor(g) }}>{l}</li>)}
            {c.failed > 0 && <li style={{ color: "var(--g-dead)" }}>Not reached</li>}</ul>}
          {several && <p className="muted">{narrow ? "" : agents.length > 12 ? "Short marks are searches, long marks are pages opened. " : "Marks above a line are searches, marks below are pages opened. "}{!narrow && notes.shown.some((n) => !n.with_request && n.status !== "missed") ? "The diamond is your note. " : ""}Pick an agent to follow it.</p>}
        </section>

        <Activity steps={feed} color={several ? color : null} words={words}
          title={`What ${who ?? (several ? "everyone" : `the ${(agents[0]?.name ?? "agent").toLowerCase()}`)} did, newest first`}
          action={who && <button type="button" className="ghost small" onClick={() => setPick(null)}>Show everyone</button>}
          wordsTitle={`In ${several ? "their" : "its"} own words`}
          before={(writing || (plan && several)) && <>
            {writing && <div className="word"><p className="kicker">Writing now</p><LiveText text={writing} lines={7} /></div>}
            {plan && several && <div className="word plan"><p className="kicker">Why this many agents</p><p>{plan.text.replace(/^./, (x) => x.toUpperCase())}</p></div>}</>} />
      </>}
    </>
  );
}
