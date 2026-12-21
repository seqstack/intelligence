import { useState } from "react";
import { api, type Row } from "../api";
import { FlagForm, FlagTag } from "../challenge";
import { Badge, DecisionForm, Empty, Tagged, useAction, useLoad, useTitle, When } from "../ui";

const VERDICT: Record<string, [string, string]> = {
  supported: ["good", "Supported"], partially_supported: ["warn", "Partly supported"], unsupported: ["bad", "Unsupported"],
  contradicted: ["bad", "Contradicted"], source_unavailable: ["warn", "Source unavailable"],
  still_supported: ["good", "Still supported"], narrower: ["warn", "True only more narrowly"], outdated: ["warn", "Out of date"],
};

const fmt = (at?: string | null) => at ? new Date(at).toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : "";
const host = (url: string) => { try { const u = new URL(url); return u.hostname.replace(/^www\./, "") + u.pathname.split("/").filter(Boolean).slice(-2).map((p) => ` › ${p}`).join(""); } catch { return url; } };

/** How we know a claim: every step from the research run to your decision, and where it is used. */
export function ClaimTrail({ id }: { id: string }) {
  const c = useLoad(() => api.get(`/claims/${id}/trail`), [id]);
  const d = c.data;
  useTitle([d?.current?.statement, "Claim"]);
  if (!d) return <div className="panel"><Empty>{c.error ?? "Loading…"}</Empty></div>;
  const cur = d.current;
  const o = d.origin;
  const v = o?.verification;
  const [tone, verdict] = v ? VERDICT[v.verdict] ?? ["muted", v.verdict] : ["muted", "Not verified"];
  const ws = d.workspace_id;
  const accepted = [...(d.decisions as Row[])].reverse().find((x) => ["created", "adopted"].includes(x.decision));
  const later = (d.versions as Row[]).filter((x) => x.version > 1);
  let step = 0;
  return (
    <div className="panel claim-trail">
      <div className="trail-meta small muted">{d.workspace?.name} · version {cur.version} · recorded <When at={cur.recorded_at} /></div>
      <h1 className="claim-title"><Tagged text={cur.statement} /></h1>
      <div className="row wrap">
        <Badge>{cur.status}</Badge>
        {v && <Badge tone={tone}>{verdict}</Badge>}
        {cur.confidence && <span className={`conf ${cur.confidence} small`}>{cur.confidence[0].toUpperCase() + cur.confidence.slice(1)} confidence</span>}
        {d.open_flag && <FlagTag flag={d.open_flag} />}
      </div>
      {cur.limitations?.length > 0 && <p className="muted">Limits: {cur.limitations.join("; ")}</p>}

      {d.flags.filter((f: Row) => f.status !== "resolved").map((f: Row) => <OpenFlag key={f.id} f={f} reload={c.reload} />)}

      <h2 className="trail-h">How we know this</h2>
      <ol className="trail">
        {o?.research_job && (
          <li>
            <span className="trail-n">{++step}</span>
            <div>
              <div className="trail-when">{fmt(o.research_job.created_at)} · {o.research_job.kind === "maintenance" ? "watch re-research" : "research run"}{o.research_job.mode && `, ${o.research_job.mode} mode`}</div>
              <p><b>An agent was asked</b> {o.research_job.title.replace(/^Research:\s*/i, "")}</p>
              <p className="small muted">{[o.counts.knowledge > 0 && "It checked your knowledge first",
                o.counts.searches > 0 && `searched the web ${o.counts.searches} ${o.counts.searches === 1 ? "time" : "times"}`,
                o.counts.reads > 0 && `read ${o.counts.reads} ${o.counts.reads === 1 ? "page" : "pages"}`].filter(Boolean).join(", ").replace(/^./, (c) => c.toUpperCase()) || "No steps were recorded"}.</p>
              <a className="small" href={`#/${ws}/studio/${o.research_job.id}`}>Replay the run</a>
            </div>
          </li>
        )}
        {o?.evidence?.length > 0 && (
          <li>
            <span className="trail-n">{++step}</span>
            <div>
              <div className="trail-when">{o.evidence.length === 1 ? "The source it rests on" : `The ${o.evidence.length} sources it rests on`}</div>
              {o.evidence.map((e: Row, i: number) => (
                <figure key={i} className={`source-quote ${e.relation}`}>
                  <figcaption><a href={e.url} target="_blank" rel="noreferrer">{host(e.url)}</a>
                    <span className="muted"> · {e.source_type.replace(/_/g, " ")}{e.relation !== "supports" && ` · ${e.relation}`}</span></figcaption>
                  {e.excerpt && <blockquote>“{e.excerpt}”</blockquote>}
                  {e.locator && <div className="small muted">{e.locator}</div>}
                </figure>
              ))}
            </div>
          </li>
        )}
        {v && (
          <li>
            <span className="trail-n">{++step}</span>
            <div>
              <div className="trail-when">{fmt(v.at)} · separate verification run, without the agent's reasoning</div>
              <p><b>A verifier re-read the {o.evidence.length === 1 ? "page" : "pages"} and judged the wording</b></p>
              <dl className="verdict-grid">
                <div><dt>Verdict</dt><dd><Badge tone={tone}>{verdict}</Badge></dd></div>
                <div className="wide"><dt>Verifier's note</dt><dd>{v.note || "No note."}</dd></div>
                <div><dt>Narrower wording</dt><dd>{v.corrected_statement || "None needed"}</dd></div>
                <div><dt>Retraction check</dt><dd>{v.retraction_or_withdrawal_found ? <span className="bad-text">Found a retraction or withdrawal</span> : "No retraction or withdrawal found"}</dd></div>
              </dl>
              {o.verification_job && <a className="small" href={`#/${ws}/studio/${o.verification_job.id}`}>Replay the verification</a>}
            </div>
          </li>
        )}
        {accepted && (
          <li>
            <span className="trail-n">{++step}</span>
            <div>
              <div className="trail-when">{fmt(accepted.decided_at)}</div>
              <p><b>{accepted.decided_by === "verifier" ? "Published on the verifier's verdict" : "You accepted it"}</b>, and it became claim version 1.</p>
              <p className="small muted">{accepted.decided_by === "verifier"
                ? "Automatic publishing is on: supported findings go live; everything else waits for you."
                : "Agents only propose. Nothing reaches the wiki until it is accepted."}</p>
            </div>
          </li>
        )}
        {later.slice().reverse().map((x: Row) => (
          <li key={x.id}>
            <span className="trail-n">{++step}</span>
            <div>
              <div className="trail-when">{fmt(x.recorded_at)} · version {x.version}</div>
              <p><b>{x.status === "withdrawn" ? "Withdrawn" : "Revised"}</b>{x.status !== "withdrawn" && <>: {x.statement}</>}</p>
              {x.change_note && <p className="small muted">Why: {x.change_note}</p>}
            </div>
          </li>
        ))}
        {!o && <li><span className="trail-n">{++step}</span><div><p>Recorded directly, not from a research run.</p></div></li>}
      </ol>

      {!d.open_flag && cur.status !== "withdrawn" && (
        <section className="challenge-box">
          <h2 className="trail-h">Think it's wrong?</h2>
          <p className="small muted">Marking it flags every place it is used and starts a re-check. You decide on the result.</p>
          <FlagForm claimId={d.id} onDone={() => c.reload()} />
        </section>
      )}

      <h2 className="trail-h">Where it is used</h2>
      {d.topics.length + d.dependents.length + d.asks.length === 0 ? <p className="muted small">Not used in a page, skill or answer yet.</p> : (
        <ul className="used-in">
          {d.topics.map((t: Row) => <li key={t.id}><a href={`#/${ws}/wiki/${t.id}`}>{t.title}</a><span className="muted small"> · {t.has_lesson ? "article" : "no article yet"}</span></li>)}
          {d.dependents.map((s: Row) => <li key={s.version_id}><a href={`#/${ws}/skills/${s.id}`}>{s.name}</a><span className="muted small"> · skill v{s.version}{s.active && ", live"}</span></li>)}
          {d.asks.map((a: Row) => <li key={a.job_id}>{a.thread_id ? <a href={`#/${ws}/ask/${a.thread_id}`}>{a.question}</a> : <span>{a.question}</span>}<span className="muted small"> · answer</span></li>)}
        </ul>
      )}

      {d.flags.some((f: Row) => f.status === "resolved") && <>
        <h2 className="trail-h">Earlier challenges</h2>
        <ul className="used-in">{d.flags.filter((f: Row) => f.status === "resolved").map((f: Row) => (
          <li key={f.id}>Marked {f.label} <When at={f.created_at} /> · <b>{f.resolution}</b>{f.resolution_note && <span className="muted"> · {f.resolution_note}</span>}</li>))}</ul>
      </>}

      <OwnerEdit id={d.id} reload={c.reload} />
    </div>
  );
}

function OpenFlag({ f, reload }: { f: Row; reload: () => void }) {
  const out = f.recheck?.output as Row | undefined;
  const [statement, setStatement] = useState<string>(out?.suggested_statement || f.statement || "");
  const [note, setNote] = useState("");
  const { run, busy } = useAction();
  const decide = (action: string) => run(() => api.post(`/flags/${f.id}/resolve`, { action, statement, note }),
    { keep: "Kept as it is", revise: "Claim revised", withdraw: "Claim withdrawn", dismiss: "Mark removed" }[action]).then(reload);
  const [tone, verdict] = out ? VERDICT[out.verdict] ?? ["muted", out.verdict] : ["muted", ""];
  const job = f.recheck;
  return (
    <section className="flag-box" aria-label="Your challenge">
      <div className="row wrap"><FlagTag flag={f} /><span className="muted small">since <When at={f.created_at} /></span></div>
      {f.note && <p className="small">Your note: {f.note}</p>}
      {job && ["queued", "running"].includes(job.status) && <p className="small"><span className="pulse" /> The re-check is {job.status === "queued" ? "waiting for the worker" : "reading the sources"}.
        {" "}<a href={`#/${f.workspace_id}/studio/${job.id}`}>Watch it work</a></p>}
      {job && job.status === "failed" && <p className="small bad-text">The re-check failed: {job.status_reason}.
        {" "}<button className="link-button" disabled={busy} onClick={() => run(() => api.post(`/flags/${f.id}/recheck`), "Re-check started").then(reload)}>Try again</button></p>}
      {out && <>
        <p><b>Re-check result:</b> <Badge tone={tone}>{verdict}</Badge></p>
        {out.note && <p className="small">{out.note}</p>}
        {(out.sources_checked ?? []).length > 0 && <ul className="small checked">{out.sources_checked.map((s: Row, i: number) => (
          <li key={i}><a href={s.url} target="_blank" rel="noreferrer">{host(s.url)}</a>: {s.finding}{s.quote && <blockquote>“{s.quote}”</blockquote>}</li>))}</ul>}
        {(out.newer_sources ?? []).length > 0 && <><p className="small"><b>Newer sources it found</b></p><ul className="small checked">{out.newer_sources.map((s: Row, i: number) => (
          <li key={i}><a href={s.url} target="_blank" rel="noreferrer">{s.title || host(s.url)}</a>: {s.what_it_says}</li>))}</ul></>}
      </>}
      {!job && <button className="small" disabled={busy} onClick={() => run(() => api.post(`/flags/${f.id}/recheck`), "Re-check started").then(reload)}>Start a re-check</button>}
      <div className="flag-decide">
        <label className="small muted" htmlFor={`st-${f.id}`}>{out?.suggested_statement ? "Suggested wording (edit before revising)" : "Revised wording, if you revise it"}</label>
        <textarea id={`st-${f.id}`} rows={2} value={statement} onChange={(e) => setStatement(e.target.value)} />
        <input placeholder="Why (optional; recorded with your decision)" value={note} onChange={(e) => setNote(e.target.value)} />
        <div className="row wrap">
          <button className="primary" disabled={busy || !statement.trim()} onClick={() => decide("revise")}>Revise the claim</button>
          <button disabled={busy} onClick={() => decide("keep")}>Keep it as it is</button>
          <button className="bad" disabled={busy} onClick={() => decide("withdraw")}>Withdraw it</button>
          <button className="ghost" disabled={busy} onClick={() => decide("dismiss")}>Remove my mark</button>
        </div>
      </div>
    </section>
  );
}

function OwnerEdit({ id, reload }: { id: string; reload: () => void }) {
  const [open, setOpen] = useState(false);
  const { run, busy } = useAction();
  return (
    <details className="owner-edit" open={open} onToggle={(e) => setOpen((e.target as HTMLDetailsElement).open)}>
      <summary className="small">Revise or withdraw it yourself</summary>
      {open && <DecisionForm busy={busy} extra={[{ key: "statement", label: "New statement (leave empty to keep)", multiline: true }]}
        options={[{ value: "revise", label: "Publish revision", tone: "primary" }, { value: "withdraw", label: "Withdraw claim", tone: "bad" }]}
        onSubmit={(dec, rationale, x) => run(() => api.post(`/claims/${id}/revise`, {
          statement: x.statement ?? "", rationale, withdraw: dec === "withdraw" }), "Claim updated").then(() => { setOpen(false); reload(); })} />}
    </details>
  );
}
