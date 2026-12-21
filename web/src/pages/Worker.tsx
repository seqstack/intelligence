import { useEffect, useState } from "react";
import { api, type Row } from "../api";
import type { PageProps } from "../App";
import { Badge, Empty, money, PageHead, useAction, useLoad, usePoll, When } from "../ui";
import { Console } from "../console";
import { useLive } from "../live";

/** What each kind of job means, in plain words. */
const DOING: Record<string, string> = {
  research: "Researching", maintenance: "Re-researching a watched topic", verification: "Verifying findings",
  topic_article: "Writing and fact-checking an article", topic_banner: "Drawing a banner", fact_art: "Drawing a fact of the day",wiki_organize: "Organising the wiki",
  ask: "Answering a question", skill_author: "Writing a skill", eval_author: "Writing test cases",
  evaluation: "Evaluating a skill", skill_apply: "Running a skill", reflection: "Reflecting on feedback",
};
const doing = (k: string) => DOING[k] ?? k.replace(/_/g, " ");

export function duration(s: number): string {
  s = Math.max(0, Math.round(s));
  if (s < 60) return `${s} s`;
  const m = Math.round(s / 60);
  return m < 60 ? `${m} min` : `${Math.floor(m / 60)} h ${m % 60} min`;
}

export default function Worker({ ws }: PageProps) {
  const w = useLoad(() => api.get("/worker"), []);
  usePoll(w.reload, 3000);
  const d = w.data;
  return (
    <div className="page worker-page">
      <PageHead title="Worker" sub="What the worker is doing right now, what it will do next, and what it just finished."
        actions={<a className="button small" href={`#/${ws.id}/status`}>Rate limits and watches</a>} />
      {!d ? <Empty>{w.error ?? "Loading…"}</Empty> : <>
        {d.workers.length === 0 && (
          <div className="notice warn">No worker is running, so nothing below will move. Start one with
            <code>python -m intelligence worker</code>.</div>)}
        {d.blocked_until && (
          <div className="notice warn">A subscription rate limit is active. The worker takes no new jobs until
            {" "}{new Date(d.blocked_until * 1000).toLocaleString()}; estimates below ignore the wait.</div>)}

        <section aria-label="Working on now" className="worker-now">
          {d.current.map((j: Row) => <NowCard key={j.id} j={j} reload={w.reload} />)}
          {d.current.length === 0 && d.workers.length > 0 && (
            <div className="card idle">
              <h2>Idle</h2>
              <p className="muted">{d.queue.length ? "About to take the next job." : d.scheduled.length
                ? <>Nothing to do until <When at={d.scheduled[0].run_after} />.</> : "Nothing is queued."}</p>
            </div>
          )}
        </section>

        <section className="card worker-list" aria-label="Up next">
          <div className="list-head"><h2>Up next</h2><span className="muted small">
            {d.queue.length ? `${d.queue.length} in line · taken in this order, one at a time` : "The queue is empty."}</span></div>
          <ol>{d.queue.map((j: Row, i: number) => (
            <li key={j.id}>
              <span className="pos">{i + 1}</span>
              <span className="grow">
                <a href={`#/${j.workspace_id}/studio/${j.id}`}>{j.title}</a>
                <span className="muted small">{doing(j.kind)}
                  {j.status_reason && ` · ${j.status_reason}`}</span>
              </span>
              <span className="eta small">{i === 0 && j.eta_s < 10 ? "next" : `in ~${duration(j.eta_s)}`}
                <span className="muted"> · usually {duration(j.typical_s)}</span></span>
            </li>))}
          </ol>
          {d.scheduled.length > 0 && <>
            <h3>Waiting on purpose</h3>
            <ul className="scheduled">{d.scheduled.map((j: Row) => (
              <li key={j.id} className="small">
                <a href={`#/${j.workspace_id}/studio/${j.id}`}>{j.title}</a>
                <span className="muted"> · not before <When at={j.run_after} />
                  {j.kind === "wiki_organize" ? " (collects further changes first)" : j.status_reason ? ` (${j.status_reason})` : ""}</span>
              </li>))}
            </ul>
          </>}
        </section>

        <section className="card worker-list" aria-label="Recently finished">
          <div className="list-head"><h2>Recently finished</h2></div>
          <ol>{d.recent.map((j: Row) => (
            <li key={j.id}>
              <Badge>{j.status}</Badge>
              <span className="grow">
                <a href={`#/${j.workspace_id}/studio/${j.id}`}>{j.title}</a>
                <span className="muted small">{doing(j.kind)}
                  {j.status_reason && ` · ${j.status_reason}`}</span>
              </span>
              <span className="eta small muted">{j.took_s != null && `took ${duration(j.took_s)} · `}{money(j.notional_cost_usd)} · <When at={j.finished_at} /></span>
            </li>))}
          </ol>
        </section>
      </>}
    </div>
  );
}

function NowCard({ j, reload }: { j: Row; reload: () => void }) {
  const [now, setNow] = useState(Date.now());
  useEffect(() => { const t = setInterval(() => setNow(Date.now()), 1000); return () => clearInterval(t); }, []);
  const elapsed = (now - new Date(j.started_at).getTime()) / 1000;
  const share = Math.min(0.95, elapsed / Math.max(1, j.typical_s));
  const { run, busy } = useAction();
  return (
    <article className="card now">
      <div className="now-head">
        <span className="live-dot" aria-hidden="true" />
        <span className="doing">{doing(j.kind)}</span>
        <span className="grow" />
        <button className="bad small" disabled={busy || j.status === "cancel_requested"} onClick={() =>
          run(() => api.post(`/jobs/${j.id}/cancel`), "Cancellation requested").then(reload)}>
          {j.status === "cancel_requested" ? "Stopping…" : "Stop"}</button>
      </div>
      <h2><a href={`#/${j.workspace_id}/studio/${j.id}`}>{j.title}</a></h2>
      <div className="now-meta small">
        <span><b>{duration(elapsed)}</b> so far · usually about {duration(j.typical_s)}</span>
        <span>{money(j.notional_cost_usd)} so far</span>
        {j.attempts > 1 && <span className="warn-text">attempt {j.attempts} of {j.max_attempts}</span>}
        <span className="muted">{j.locked_by}</span>
      </div>
      <div className="now-bar" role="progressbar" aria-label="Time used compared with a typical run"
        aria-valuenow={Math.round(share * 100)} aria-valuemin={0} aria-valuemax={100}>
        <span style={{ width: `${share * 100}%` }} />
      </div>
      <LiveConsole j={j} />
    </article>
  );
}

/** The Engine room's console for this run, once the live view knows it. */
function LiveConsole({ j }: { j: Row }) {
  const live = useLive().find((x) => x.id === j.id);
  return live ? <Console job={live} ws={j.workspace_id} /> : <p className="muted small">Waiting for the first step…</p>;
}
