import { useEffect, useMemo, useState } from "react";
import { api, type Row, TERMINAL } from "../api";
import { AgentNote, clock, LiveText, useLive, verb } from "../live";
import { Empty, money, plain, useLoad, usePoll } from "../ui";

const reduced = () => window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;

/** A run told as steps: what each agent searched, read and wrote. Live while it runs; replayable after. */
export function Story({ job }: { job: Row }) {
  const active = !TERMINAL.has(job.status) && job.status !== "verifying";
  const story = useLoad(() => api.get(`/jobs/${job.id}/story`), [job.id]);
  usePoll(story.reload, 2500, active);
  const live = useLive().find((j) => j.id === job.id);
  const [replay, setReplay] = useState<number | null>(null);
  const steps: Row[] = story.data?.steps ?? [];

  useEffect(() => {
    if (replay === null) return;
    if (replay >= steps.length) { setReplay(null); return; }
    const t = setTimeout(() => setReplay(replay + 1), 320);
    return () => clearTimeout(t);
  }, [replay, steps.length]);

  const shown = useMemo(() => {
    const list = replay === null ? steps : steps.slice(0, replay);
    return [...list].reverse();
  }, [steps, replay]);

  if (!story.data) return <Empty>{story.error ?? "Loading…"}</Empty>;
  const s = story.data;
  const c = s.counts;
  return (
    <div className="story">
      {live && (
        <section className="doing-now" aria-label="What it is doing now">
          <div className="doing-head"><span className="live-dot" aria-hidden="true" /><b>{live.agent}</b> is {verb(live)}
            <span className="grow" /><span className="mono small muted">{live.live?.words ?? 0} words</span></div>
          {live.live?.doing?.includes(":") && <p className="small muted doing-target">{live.live.doing.split(":").slice(1).join(":").trim()}</p>}
          <LiveText text={live.live?.text} lines={9} empty="Thinking before it writes…" />
        </section>
      )}
      <div className="story-sum">
        <span><b>{c.searches}</b> {c.searches === 1 ? "web search" : "web searches"}</span>
        <span><b>{c.reads}</b> {c.reads === 1 ? "page" : "pages"} read</span>
        {c.knowledge > 0 && <span><b>{c.knowledge}</b> {c.knowledge === 1 ? "check" : "checks"} of your knowledge</span>}
        {c.helpers > 0 && <span><b>{c.helpers}</b> {c.helpers === 1 ? "helper" : "helpers"}</span>}
        <span><b>{money(job.notional_cost_usd)}</b> notional</span>
        <span className="grow" />
        {!active && steps.length > 3 && (replay === null
          ? <button className="small" onClick={() => setReplay(reduced() ? steps.length : 1)}>Replay the run</button>
          : <button className="small" onClick={() => setReplay(null)}>Show all</button>)}
      </div>
      {s.domains.length > 0 && (
        <div className="story-domains small">{s.domains.slice(0, 8).map((d: Row) => (
          <span key={d.domain} className="lchip">{d.domain}{d.n > 1 && ` · ${d.n}`}</span>))}</div>
      )}
      <h3 className="story-h">What it did <span className="muted small">newest first{!active && " · every step is kept"}</span></h3>
      {shown.length === 0 ? <Empty>{active ? "Waiting for the first step…" : "No steps were recorded for this run."}</Empty> : (
        <ol className="steps">
          {shown.map((st, i) => (
            <li key={st.seq} className={`step ${st.kind}${st.error ? " err" : ""}${replay !== null && i === 0 ? " fresh" : ""}`}>
              <span className="mono step-t">{clock(st.t)}</span>
              <span className="step-who">{st.who}</span>
              <div className="step-body">
                {/[*`#[|]|\n/.test(st.text) && !st.url ? <><b>{st.verb}</b><AgentNote text={st.text} /></> : <span><b>{st.verb}</b> {st.url ? <a href={st.url} target="_blank" rel="noreferrer">{plain(st.text)}</a> : plain(st.text)}</span>}
                {st.detail && <span className="small muted step-detail">{plain(st.detail)}</span>}
                {st.error && <span className="small bad-text">{st.error}</span>}
              </div>
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}
