import { useState } from "react";
import { api, type Row } from "../api";
import type { PageProps } from "../App";
import { Badge, Empty, money, PageHead, Section, useAction, useLoad, usePoll, When } from "../ui";

export default function Status({ ws }: PageProps) {
  const s = useLoad(() => api.get("/status"), []);
  usePoll(s.reload, 8000);
  const d = s.data;
  return (
    <div className="page">
      <PageHead title="Status" sub="Subscription rate limits, the job queue, workers and scheduled maintenance." />
      {!d ? <Empty>{s.error ?? "Loading…"}</Empty> : <>
        <div className="card"><Section title="Subscription rate limits">
          <p className="muted small">Read from Claude Code's RateLimitEvent. Jobs pause before a limit is hit and resume
            after it resets. Usage beyond the subscription (overage) is never used silently: a job halts instead.</p>
          {d.blocked_until && <div className="banner warn">New work is blocked until {new Date(d.blocked_until * 1000).toLocaleString()}.</div>}
          <table>
            <thead><tr><th>Window</th><th>Status</th><th>Used</th><th>Resets</th><th>Overage</th><th>Seen</th></tr></thead>
            <tbody>{Object.entries(d.rate_limits).map(([k, v]) => { const r = v as Row; return (
              <tr key={k}><td>{k.replace(/_/g, " ").replace(/^./, (x) => x.toUpperCase())}</td><td><Badge tone={r.status === "allowed" ? "good" : r.status === "allowed_warning" ? "warn" : "bad"}>{r.status}</Badge></td>
                <td>{r.utilization != null ? `${Math.round(r.utilization * 100)}%` : "–"}</td>
                <td>{r.resets_at ? new Date(r.resets_at * 1000).toLocaleString() : "–"}</td>
                <td>{r.overage_status ?? "–"}</td><td><When at={new Date(r.observed_at * 1000).toISOString()} /></td></tr>); })}</tbody>
          </table>
          {Object.keys(d.rate_limits).length === 0 && <Empty>No rate-limit events observed yet.</Empty>}
        </Section></div>
        <div className="card"><Section title="Workers and queue">
          <ul className="memories">{d.workers.filter((w: Row) => w.alive).map((w: Row) => <li key={w.worker_id}><span className="dot good" /> {w.worker_id} · running, last seen <When at={w.seen_at} /></li>)}</ul>
          {d.workers.some((w: Row) => !w.alive) && <p className="muted small">{d.workers.filter((w: Row) => !w.alive).length} earlier worker
            sessions have stopped (last <When at={d.workers.find((w: Row) => !w.alive)?.seen_at} />).</p>}
          {d.workers.length === 0 && <p className="warn-text">No worker has run yet. Start one: <code>python -m intelligence worker</code></p>}
          <p>{d.queue.map((q: Row) => <span key={q.status} className="chip"><Badge>{q.status}</Badge> {q.n}</span>)}</p>
          <p className="small">Notional cost, last 7 days: <b>{money(d.cost_7d)}</b> <span className="muted">(what the API would have cost; covered by the subscription)</span></p>
          <ul className="small">{d.running.map((j: Row) => (
            <li key={j.id}><a href={`#/${j.workspace_id}/studio/${j.id}`}>{j.title}</a> <Badge>{j.status}</Badge> {j.kind} {money(j.notional_cost_usd)}</li>))}</ul>
        </Section></div>
        <div className="card"><Watches ws={ws} /></div>
        <div className="card"><Section title="Recent rate-limit observations">
          <table className="small"><thead><tr><th>When</th><th>Window</th><th>Status</th><th>Decision</th><th>Reason</th></tr></thead>
            <tbody>{d.recent_limits.map((r: Row) => (
              <tr key={r.id}><td><When at={r.observed_at} /></td><td>{r.rate_limit_type}</td><td>{r.status}</td><td>{r.decision}</td><td>{r.reason}</td></tr>))}</tbody></table>
        </Section></div>
      </>}
    </div>
  );
}

function Watches({ ws }: { ws: Row }) {
  const w = useLoad(() => api.get<Row[]>(`/workspaces/${ws.id}/watches`), [ws.id]);
  const [query, setQuery] = useState("");
  const [days, setDays] = useState(14);
  const { run, busy } = useAction();
  return (
    <Section title={"Domain maintenance"}>
      <p className="muted small">A watch periodically re-researches a topic and stages only new or challenging findings for
        review. Watches are off until you enable them, because scheduled research uses your subscription's usage.</p>
      <ul>{w.data?.map((x) => (
        <li key={x.id} className="row">
          <label className="inline"><input type="checkbox" checked={x.enabled} disabled={busy} onChange={(e) =>
            run(() => api.patch(`/watches/${x.id}`, { enabled: e.target.checked }), e.target.checked ? "Enabled" : "Disabled").then(w.reload)} /> {x.query}</label>
          <span className="muted small">every {x.cadence_days} days · last run {x.last_run_at ? <When at={x.last_run_at} /> : "never"}</span>
          {x.last_job_id && <a className="small" href={`#/${ws.id}/studio/${x.last_job_id}`}>last job</a>}
          <button className="ghost small" disabled={busy} onClick={() => run(() => api.del(`/watches/${x.id}`)).then(w.reload)}>remove</button>
        </li>))}</ul>
      <div className="row">
        <input placeholder="Topic to watch, e.g. Google product structured data requirements" value={query} onChange={(e) => setQuery(e.target.value)} />
        <input type="number" min={1} value={days} onChange={(e) => setDays(Number(e.target.value))} style={{ width: 70 }} /> days
        <button disabled={busy || query.length < 3} onClick={() => run(() => api.post(`/workspaces/${ws.id}/watches`, { query, cadence_days: days }), "Watch added (disabled)").then(() => { setQuery(""); w.reload(); })}>Add watch</button>
      </div>
    </Section>
  );
}
