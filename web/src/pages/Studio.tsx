import { useEffect, useRef, useState } from "react";
import { api, type Row, TERMINAL } from "../api";
import { go, type PageProps } from "../App";
import { CheckView } from "../research/Check";
import type { StoryData } from "../research/model";
import { RunView } from "../research/Run";
import { Start } from "../research/Start";
import "../research/research.css";
import { Badge, Empty, Json, Markdown, money, Section, plain, useAction, useLoad, usePoll, useTitle, When } from "../ui";

/** Research: ask a question (no id, or "new?q=..."), or open a run. */
export default function Studio({ ws, id, reloadWs }: PageProps) {
  if (id && !id.startsWith("new")) return <Run key={id} id={id} reloadWs={reloadWs} />;
  const link = new URLSearchParams(id?.split("?")[1] ?? "");
  return <Start ws={ws} draft={link.get("q") ?? ""} reloadWs={reloadWs} />;
}

const VIEWS: Record<string, string> = { run: "The run", findings: "Findings", report: "Report", result: "Result", details: "Details" };

function Run({ id, reloadWs }: { id: string; reloadWs: () => void }) {
  const job = useLoad(() => api.get(`/jobs/${id}`), [id]);
  const story = useLoad(() => api.get<StoryData>(`/jobs/${id}/story`), [id]);
  const j = job.data;
  useTitle([j?.title, "Research"]);
  const active = j ? !TERMINAL.has(j.status) : false;
  const working = active && j?.status !== "verifying";
  // The independent check is the second stage of a run, not a run of its own.
  const of = j?.kind === "verification" ? j.input?.parent_job_id as string | undefined : undefined;
  useEffect(() => { if (of) window.location.replace(`#/${j!.workspace_id}/studio/${of}`); }, [of, j]);
  const last = (j?.checks as Row[] | undefined)?.at(-1), checking = !!last && !TERMINAL.has(last.status);
  const check = useLoad(() => last ? api.get<StoryData>(`/jobs/${last.id}/story`) : Promise.resolve(undefined), [last?.id, last?.status]);
  usePoll(check.reload, 2500, checking);
  usePoll(job.reload, checking ? 2500 : 4000, active || checking);
  usePoll(story.reload, 2500, working);
  // The last steps are recorded just before the status changes: read the story once more when it does.
  const status = useRef<string>(undefined);
  useEffect(() => {
    if (j && status.current && status.current !== j.status) story.reload();
    status.current = j?.status;
  }, [j, story.reload]);
  const [chosen, setChosen] = useState<string | null>(null);
  const [writing, setWriting] = useState(false); // a note half written keeps you on this view when the run ends
  if (!j || of) return <div className="r-page"><h1 className="sr-only">Research</h1><Empty>{job.error ?? "Loading…"}</Empty></div>;
  const research = j.kind === "research" || j.kind === "maintenance";
  const views = research ? ["run", "findings", "report", "details"] : ["run", "result", "details"];
  const view = chosen ?? (!writing && research && (TERMINAL.has(j.status) || j.status === "verifying") && j.findings.length ? "findings" : "run");
  const unique = (j.findings as Row[]).filter((f) => !f.duplicate_of), n = unique.length, done = unique.filter((f) => f.verification).length;
  return (
    <div className="r-page r-run">
      <div className="r-bar">
        <a className="r-back" href={`#/${j.workspace_id}/studio`}>All research</a>
        <nav className="r-views" aria-label="Views of this run">{views.map((v) => (
          <button key={v} type="button" aria-current={v === view ? "true" : undefined} onClick={() => setChosen(v)}>{VIEWS[v]}{v === "findings" && n > 0 && <span>{checking ? `${done}/${n}` : n}</span>}</button>))}</nav>
        <span className="grow" />
        <RunActions job={j} check={checking ? last : undefined} reload={job.reload} />
        <a className="button r-new" href={`#/${j.workspace_id}/studio`}>New research</a>
      </div>
      {checking && view !== "findings" && <p className="r-note"><span className="live-dot sm" aria-hidden="true" />The research is done. A second agent is checking the findings against their sources: {done} of {n} so far.
        <button type="button" className="small" onClick={() => setChosen("findings")}>Watch the check</button></p>}
      {!checking && TERMINAL.has(j.status) && /^the check /.test(j.status_reason ?? "") && <p className="r-note">{j.status_reason.replace(/^./, (c: string) => c.toUpperCase())}. The verdicts so far are kept, and nothing was published.</p>}
      {["failed", "cancelled"].includes(j.status) && <p className="r-note bad">{j.status === "failed" ? "This run failed" : "This run was stopped"}{j.status_reason ? `: ${j.status_reason}` : ""}.
        {j.retry && <> <a href={`#/${j.workspace_id}/studio/${j.retry.id}`}>{retryText(j.retry.status)}</a></>}</p>}
      {active && j.status_reason && j.status !== "verifying" && <p className="r-note">{j.status_reason.replace(/^./, (c: string) => c.toUpperCase())}.</p>}
      {view !== "run" && ["verifying", "review_ready", "published"].includes(j.status) && story.data?.notes?.some((n) => n.status === "missed") && <p className="r-note">Your last note came too late for this run.
        <button type="button" className="small" onClick={() => setChosen("run")}>See the note</button></p>}
      {view === "run" && (story.data ? <RunView job={j} story={story.data} reload={story.reload} onWriting={setWriting} /> : <Empty>{story.error ?? "Loading…"}</Empty>)}
      {view === "findings" && <CheckView key={last?.id} job={j} story={story.data} check={check.data} checking={checking} reload={job.reload} />}
      {view === "report" && <div className="r-read"><h1>{j.title}</h1><Report job={j} reload={job.reload} /></div>}
      {view === "result" && <div className="r-read"><h1>{j.title}</h1><JobOutput job={j} /></div>}
      {view === "details" && <Details job={j} />}
    </div>
  );
}

/** Where "Try again" on this run got to. */
const retryText = (status: string) =>
  status === "queued" ? "Tried again: waiting in the queue." : TERMINAL.has(status) ? `Tried again: that run ${status === "failed" ? "failed too" : status.replace("_", " ")}.`
    : "Tried again: running now.";

function RunActions({ job, check, reload }: { job: Row; check?: Row; reload: () => void }) {
  const { run, busy } = useAction();
  const [ask, setAsk] = useState<string | null>(null);
  const research = job.kind === "research" || job.kind === "maintenance";
  const open = (r?: Row) => r && go({ section: "studio", id: r.id });
  const done = ["review_ready", "published"].includes(job.status);
  return (
    <div className="r-actions">
      {!TERMINAL.has(job.status) && job.status !== "verifying" && <button type="button" className="bad" disabled={busy || job.status === "cancel_requested"}
        onClick={() => run(() => api.post(`/jobs/${job.id}/cancel`), "Stopping").then(reload)}>{job.status === "cancel_requested" ? "Stopping…" : "Stop"}</button>}
      {check && <button type="button" className="bad" disabled={busy || check.status === "cancel_requested"}
        onClick={() => run(() => api.post(`/jobs/${check.id}/cancel`), "Stopping the check").then(reload)}>{check.status === "cancel_requested" ? "Stopping…" : "Stop the check"}</button>}
      {["failed", "cancelled"].includes(job.status) && !(job.retry && !TERMINAL.has(job.retry.status)) && <button type="button" disabled={busy}
        onClick={() => run(() => api.post(`/jobs/${job.id}/retry`), "Queued again").then(open)}>Try again</button>}
      {research && done && job.findings.some((f: Row) => !f.verification && !f.duplicate_of) && <button type="button" disabled={busy}
        onClick={() => run(() => api.post(`/jobs/${job.id}/verify`), "Check queued").then(reload)}>Check the rest</button>}
      {research && done && <button type="button" aria-expanded={ask !== null} onClick={() => setAsk(ask === null ? "" : null)}>Follow up</button>}
      {ask !== null && <form className="r-follow" onSubmit={(e) => { e.preventDefault(); run(() => api.post(`/jobs/${job.id}/follow-up`, { prompt: ask }), "Follow-up queued").then(open); }}>
        <label htmlFor="r-follow-q">What should it look into next? It starts from this report.</label>
        <textarea id="r-follow-q" rows={3} autoFocus value={ask} onChange={(e) => setAsk(e.target.value)} onKeyDown={(e) => e.key === "Escape" && setAsk(null)} />
        <div className="row"><button className="primary" disabled={busy || ask.trim().length < 3}>Start the follow-up</button>
          <button type="button" className="ghost" onClick={() => setAsk(null)}>Cancel</button></div></form>}
    </div>
  );
}

function Report({ job, reload }: { job: Row; reload: () => void }) {
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState("");
  const { run, busy } = useAction();
  if (!job.report) return <Empty>No report yet.</Empty>;
  return editing ? (
    <div className="report-edit">
      <textarea rows={24} value={text} onChange={(e) => setText(e.target.value)} />
      <div className="row">
        <button className="primary" disabled={busy} onClick={() =>
          run(() => api.put(`/reports/${job.report.id}`, { body_md: text }), "Report saved").then(() => { setEditing(false); reload(); })}>Save</button>
        <button onClick={() => setEditing(false)}>Cancel</button>
      </div>
    </div>
  ) : (
    <div>
      <div className="row right">
        {job.report.edited && <Badge tone="muted">edited</Badge>}
        <button className="ghost" onClick={() => { setText(job.report.body_md); setEditing(true); }}>Edit</button>
      </div>
      <Markdown text={job.report.body_md} />
    </div>
  );
}

function JobOutput({ job }: { job: Row }) {
  const out = job.output as Row | null;
  if (!out) return <Empty>{TERMINAL.has(job.status) ? "No output." : "Working…"}<pre className="prompt">{job.prompt}</pre></Empty>;
  const link = (section: string, oid?: string) => oid && (
    <button className="primary" onClick={() => go({ section, id: oid })}>Open</button>);
  switch (job.kind) {
    case "skill_apply":
      return (
        <div>
          <h4>Task</h4><pre className="prompt">{job.prompt}</pre>
          <h4>Output (skill v{out.skill_version})</h4>
          {out.stale_claims > 0 && <div className="banner warn">{out.stale_claims} knowledge claim(s) this skill depends on changed since it was approved.</div>}
          <Markdown text={out.output ?? ""} />
          <Feedback executionId={out.execution_id} />
        </div>
      );
    case "skill_author":
      return <div><p>Decision: <b>{out.decision}</b> {out.rationale}</p>{link("skills", job.input?.skill_id ?? out.skill_id)}<Json value={out} /></div>;
    case "evaluation":
      return <div>{link("skills", job.input?.skill_id)}<EvalSummary summary={out.summary} /></div>;
    case "recheck":
      return <div><p>Verdict: <b>{String(out.verdict ?? "").replace(/_/g, " ")}</b></p><p>{out.note}</p>
        {out.suggested_statement && <p className="small">Suggested wording: {out.suggested_statement}</p>}
        {job.input?.claim_id && <a className="button primary" href={`#/${job.workspace_id}/knowledge/${job.input.claim_id}`}>Decide on the claim</a>}</div>;
    case "reflection":
      return <div><p>Recommended: <b>{out.recommended_action}</b></p>{link("wisdom", out.reflection_id)}</div>;
    default:
      return <Json value={out} />;
  }
}

export function EvalSummary({ summary }: { summary: Row }) {
  if (!summary) return null;
  const v = summary.variants ?? {};
  return (
    <div className="eval-summary">
      <table>
        <thead><tr><th>Variant</th><th>Pass rate</th><th>Mean score</th><th>Runs</th></tr></thead>
        <tbody>{Object.entries(v).map(([k, x]) => { const r = x as Row; return (
          <tr key={k}><td>{r.label ?? k}</td><td>{Math.round(r.pass_rate * 100)}%</td><td>{r.mean_score}</td><td>{r.n}</td></tr>); })}</tbody>
      </table>
      {summary.critical_failures?.length > 0 && <p className="bad-text">Critical failures: {summary.critical_failures.join(", ")}</p>}
      {summary.regressions?.length > 0 && <p className="warn-text">Regressions vs baseline: {summary.regressions.map((r: Row) => r.case + (r.critical ? " (critical)" : "")).join(", ")}</p>}
      {summary.improvements?.length > 0 && <p className="good-text">Improvements: {summary.improvements.join(", ")}</p>}
      <p className="muted small">{summary.cases} cases, {summary.independent_cases} independently authored.</p>
      {summary.per_case && (
        <table className="small">
          <thead><tr><th>Case</th><th>Kind</th><th>Source</th><th>Candidate</th><th>Baseline</th></tr></thead>
          <tbody>{summary.per_case.map((c: Row) => (
            <tr key={c.case_id}><td>{c.case}{c.critical && " ⚑"}</td><td>{c.kind}</td><td>{c.source}</td>
              <td>{passMark(c.candidate)}</td><td>{passMark(c.baseline)}</td></tr>))}</tbody>
        </table>
      )}
    </div>
  );
}

const passMark = (p: boolean | null) => p === null || p === undefined ? "–" : p ? <span className="good-text">pass</span> : <span className="bad-text">fail</span>;

export function Feedback({ executionId }: { executionId: string }) {
  const ex = useLoad(() => api.get(`/executions/${executionId}`), [executionId]);
  const [verdict, setVerdict] = useState("accepted");
  const [rating, setRating] = useState<number | "">("");
  const [correction, setCorrection] = useState("");
  const [comment, setComment] = useState("");
  const { run, busy } = useAction();
  return (
    <Section title="Your feedback">
      {ex.data?.feedback?.map((f: Row) => (
        <p key={f.id} className="small"><Badge>{f.verdict}</Badge> {f.rating && `${f.rating}/5`} {f.correction} {f.comment}</p>
      ))}
      <p className="muted small">Corrections, rejections, low ratings and comments become experience memories and
        can trigger a reflection. Plain acceptance is just recorded.</p>
      <div className="row">
        {["accepted", "corrected", "rejected"].map((v) => (
          <label key={v} className="inline"><input type="radio" checked={verdict === v} onChange={() => setVerdict(v)} /> {v}</label>
        ))}
        <select value={rating} onChange={(e) => setRating(e.target.value ? Number(e.target.value) : "")}>
          <option value="">rating</option>{[1, 2, 3, 4, 5].map((n) => <option key={n} value={n}>{n}</option>)}
        </select>
      </div>
      {verdict === "corrected" && <textarea rows={3} placeholder="What should it have said?" value={correction}
        onChange={(e) => setCorrection(e.target.value)} />}
      <textarea rows={2} placeholder="Comment (optional)" value={comment} onChange={(e) => setComment(e.target.value)} />
      <button className="primary" disabled={busy} onClick={() => run(() => api.post(`/executions/${executionId}/feedback`, {
        verdict, rating: rating || null, correction, comment,
      }), "Feedback recorded").then(() => { setComment(""); setCorrection(""); ex.reload(); })}>Record feedback</button>
    </Section>
  );
}

// ---------------------------------------------------------------- live activity

export function describe(ev: Row): string {
  const d = ev.data ?? {};
  switch (ev.type) {
    case "agent.text": return plain(d.text).replace(/^#+\s*/gm, "");
    case "tool.started": return `${toolName(d.tool)} ${short(d.input)}`;
    case "tool.completed": return d.is_error ? `tool error: ${short(d.preview)}` : `result (${d.size ?? "?"} chars)`;
    case "agent.spawned": return `spawned ${d.subagent_type ?? "worker"}: ${d.description ?? ""}`;
    case "task.started": return `worker started: ${d.description ?? ""}`;
    case "task.progress": return `working · ${d.last_tool_name ?? ""}`;
    case "task.completed": return `worker ${d.status ?? "finished"}: ${d.summary ?? ""}`;
    case "rate_limit.changed": return `rate limit ${d.status} (${d.rate_limit_type ?? ""})${d.utilization != null ? ` · ${Math.round(d.utilization * 100)}% used` : ""}`;
    case "rate_limit.decision": return `rate-limit decision: ${d.decision} (${d.reason})`;
    case "job.started": return `session started · ${d.model ?? ""}`;
    case "job.completed": return `session finished · ${money(d.notional_cost_usd)} · ${d.num_turns ?? "?"} turns`;
    case "job.failed": return `session failed: ${d.subtype ?? ""}`;
    default: return short(d);
  }
}

function toolName(t?: string) {
  return (t ?? "tool").replace(/^mcp__intelligence__/, "");
}

function short(x: unknown): string {
  if (x === undefined || x === null) return "";
  const s = typeof x === "string" ? x : JSON.stringify(x);
  return s.length > 160 ? s.slice(0, 160) + "…" : s;
}

function Details({ job }: { job: Row }) {
  const [events, setEvents] = useState<Row[]>([]);
  const [verbose, setVerbose] = useState(false);
  const checks = (job.checks ?? []) as Row[];
  const [logOf, setLogOf] = useState<string>(job.id);
  useEffect(() => {
    setEvents([]);
    let last: string | undefined;
    const es = new EventSource(`/api/jobs/${logOf}/stream`);
    es.addEventListener("job", (m) => {
      const ev = JSON.parse((m as MessageEvent).data);
      setEvents((xs) => (xs.length && xs[xs.length - 1].seq >= ev.seq ? xs : [...xs, ev]));
    });
    es.addEventListener("status", (m) => {
      const st = JSON.parse((m as MessageEvent).data);
      last = st?.status;
      if (!st || TERMINAL.has(st.status)) es.close();
    });
    es.onerror = () => { if (last && TERMINAL.has(last)) es.close(); };
    return () => es.close();
  }, [logOf]);
  const shown = verbose ? events : events.filter((e) => !["task.progress", "runtime.system", "runtime.unknown"].includes(e.type));
  const listRef = useRef<HTMLOListElement>(null);
  useEffect(() => { listRef.current?.scrollTo(0, listRef.current.scrollHeight); }, [shown.length]);
  const facts: [string, React.ReactNode][] = [["Status", <Badge key="s">{job.status}</Badge>], ["Kind", `${job.kind.replace(/_/g, " ")}${job.mode ? `, ${job.mode.replace(/_/g, " ")}` : ""}`],
    ["Cost (notional)", checks.length ? `${money(job.notional_cost_usd)}, check ${money(checks.reduce((x, c) => x + Number(c.notional_cost_usd ?? 0), 0))}` : money(job.notional_cost_usd)], ["Model", job.model ?? "Not set"], ["Attempts", `${job.attempts} of ${job.max_attempts}`], ["Started", job.started_at ? <When key="w" at={job.started_at} /> : "Not yet"]];
  return (
    <div className="r-details">
      <h1>Details of this run</h1>
      <dl className="r-facts">{facts.map(([k, v]) => <div key={k}><dt>{k}</dt><dd>{v}</dd></div>)}</dl>
      {job.status_reason && <p>{job.status_reason}</p>}
      {(job.parent_job_id || job.children?.some((c: Row) => c.kind !== "verification")) && <p className="r-kin">
        {job.parent_job_id && <a href={`#/${job.workspace_id}/studio/${job.parent_job_id}`}>The run it came from</a>}
        {job.children?.filter((c: Row) => c.kind !== "verification").map((c: Row) => <a key={c.id} href={`#/${job.workspace_id}/studio/${c.id}`}>{c.kind.replace(/_/g, " ").replace(/^./, (x: string) => x.toUpperCase())} <Badge>{c.status}</Badge></a>)}</p>}
      <h2>Request</h2>
      <pre className="prompt" tabIndex={0}>{job.prompt}</pre>
      <div className="list-head"><h2>Raw event log</h2>
        {checks.length > 0 && <select value={logOf} onChange={(e) => setLogOf(e.target.value)} aria-label="Whose log to show">
          <option value={job.id}>The research</option>
          {checks.map((c, i) => <option key={c.id} value={c.id}>{checks.length > 1 ? `Check ${i + 1}` : "The check"}</option>)}</select>}
        <label className="inline small"><input type="checkbox" checked={verbose} onChange={(e) => setVerbose(e.target.checked)} /> All events</label></div>
      <ol className="events" ref={listRef} tabIndex={0} aria-label="Raw event log">
        {shown.map((e) => (
          <li key={e.seq} className={`ev ${e.type.replace(".", "-")}`}>
            <span className="t">{new Date(e.ts).toLocaleTimeString()}</span>
            {e.agent && e.agent !== "main" && <span className="agent">{e.agent.slice(-6)}</span>}
            <span className="msg">{describe(e)}</span>
          </li>
        ))}
        {shown.length === 0 && <li className="muted">{!TERMINAL.has(job.status) ? "Waiting for the worker…" : "No events recorded."}</li>}
      </ol>
    </div>
  );
}
