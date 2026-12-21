import { useState } from "react";
import { api, type Row } from "../api";
import { go, type PageProps } from "../App";
import { Badge, DecisionForm, Empty, Markdown, PageHead, Tabs, useAction, useLoad, When } from "../ui";

export default function Wisdom({ ws, id }: PageProps) {
  const [tab, setTab] = useState(id ? "reflections" : "reflections");
  return (
    <div className="page narrow">
      <PageHead title="Wisdom" sub="Reflections ask whether experience justifies a change. Principles are scoped judgment
        rules, tested as an experiment (skill alone vs. skill with the principle) before you decide. Neither changes
        anything by itself." />
      <div><Tabs value={tab} onChange={setTab} tabs={[["reflections", "Reflections"], ["principles", "Principles"]]} />
      </div>
      {tab === "reflections" ? <Reflections ws={ws} id={id} /> : <Principles ws={ws} />}
    </div>
  );
}

function Reflections({ ws, id }: { ws: Row; id?: string }) {
  const list = useLoad(() => api.get<Row[]>(`/workspaces/${ws.id}/reflections`), [ws.id]);
  const { run, busy } = useAction();
  const [instr, setInstr] = useState<Record<string, string>>({});
  if (!list.data?.length) return <div className="card"><Empty>No reflections yet. They run from a skill, usually after your feedback, and appear here.</Empty></div>;
  return (
    <div>{list.data.map((r) => (
      <article key={r.id} className={`version ${r.id === id ? "highlight" : ""}`}>
        <header><b>{r.skill_name}</b> <Badge tone="info">{r.recommended_action.replace(/_/g, " ")}</Badge> <Badge>{r.status}</Badge>
          <span className="muted small"> Attributed to {r.attribution.replace(/_/g, " ")}{r.generalizable ? " · generalizable" : ""}</span>
          <span className="grow" /><When at={r.created_at} /></header>
        <div className="version-body">
          <Markdown text={r.assessment} />
          {r.detail?.change_summary && <><h5>Proposed change</h5><Markdown text={r.detail.change_summary} /></>}
          {r.detail?.alternatives?.length > 0 && <><h5>Alternative explanations</h5><ul className="small">{r.detail.alternatives.map((a: string, i: number) => <li key={i}>{a}</li>)}</ul></>}
          {r.detail?.uncertainties?.length > 0 && <><h5>Uncertainties</h5><ul className="small">{r.detail.uncertainties.map((a: string, i: number) => <li key={i}>{a}</li>)}</ul></>}
          {r.detail?.test_of_conclusion && <><h5>How we'd know this is wrong</h5><div className="small"><Markdown text={r.detail.test_of_conclusion} /></div></>}
          <p className="small muted">Based on {r.memory_ids.length} {r.memory_ids.length === 1 ? "memory" : "memories"}.</p>
          {r.status === "open" && <>
            {r.proposal?.instructions && <details><summary className="small">Proposed instructions (editable before creating a candidate)</summary>
              <textarea rows={12} value={instr[r.id] ?? r.proposal.instructions} onChange={(e) => setInstr({ ...instr, [r.id]: e.target.value })} /></details>}
            {r.proposal?.eval_cases?.length > 0 && <p className="small">{r.proposal.eval_cases.length} proposed regression case(s): {r.proposal.eval_cases.map((c: Row) => c.name).join(", ")}</p>}
            {r.proposal?.principle && <p className="small">Proposed principle: <i>{r.proposal.principle.statement}</i></p>}
            <DecisionForm busy={busy} options={[
              ...(r.proposal?.instructions ? [{ value: "create_candidate", label: "Create candidate version", tone: "primary" }] : []),
              ...(r.proposal?.eval_cases?.length ? [{ value: "add_eval_cases", label: "Add regression cases only" }] : []),
              ...(r.proposal?.principle ? [{ value: "propose_principle", label: "Propose principle" }] : []),
              { value: "no_change", label: "Record no change" }, { value: "dismiss", label: "Dismiss", tone: "ghost" }]}
              onSubmit={(action, rationale) => run(() => api.post(`/reflections/${r.id}/act`, {
                action, rationale, instructions: instr[r.id] ?? null }), "Done").then((x) => {
                list.reload();
                if (x?.skill_id) go({ section: "skills", id: x.skill_id });
              })} />
          </>}
        </div>
      </article>))}
    </div>
  );
}

function Principles({ ws }: { ws: Row }) {
  const list = useLoad(() => api.get<Row[]>(`/principles?workspace=${ws.id}`), [ws.id]);
  const skills = useLoad(() => api.get<Row[]>(`/workspaces/${ws.id}/skills`), [ws.id]);
  const [adding, setAdding] = useState(false);
  const [p, setP] = useState<Row>({ statement: "", triggering_conditions: "", recommended_judgment: "", exceptions: "", rationale: "", global: false });
  const [skill, setSkill] = useState("");
  const { run, busy } = useAction();
  return (
    <div>
      <button className={adding ? "" : "primary"} onClick={() => setAdding(!adding)}>{adding ? "Close" : "Propose a principle"}</button>
      {adding && (
        <div className="form card">
          {[["statement", "Principle (a testable judgment rule)"], ["triggering_conditions", "When it applies"],
            ["recommended_judgment", "What to do"], ["exceptions", "Exceptions"], ["rationale", "Why"]].map(([k, l]) => (
            <textarea key={k} rows={2} placeholder={l} value={p[k]} onChange={(e) => setP({ ...p, [k]: e.target.value })} />))}
          <label className="inline"><input type="checkbox" checked={p.global} onChange={(e) => setP({ ...p, global: e.target.checked })} /> cross-workspace (only the statement is shared, never evidence)</label>
          <button className="primary" disabled={busy || !p.statement} onClick={() => {
            const { global, ...spec } = p;
            run(() => api.post("/principles", { ...spec, workspace_id: global ? null : ws.id }), "Principle proposed").then(() => { setAdding(false); list.reload(); });
          }}>Propose</button>
        </div>
      )}
      {list.data?.map((x) => (
        <article key={x.id} className="version">
          <header><b>{x.statement}</b> <Badge>{x.status}</Badge> {x.workspace_id ? <Badge tone="muted">this workspace</Badge> : <Badge tone="info">cross-workspace</Badge>}
            <span className="grow" /><When at={x.created_at} /></header>
          <div className="version-body">
            <div className="grid2 small">
              <div><h5>When</h5>{x.triggering_conditions || "–"}</div><div><h5>Judgment</h5>{x.recommended_judgment || "–"}</div>
              <div><h5>Exceptions</h5>{x.exceptions || "–"}</div><div><h5>Rationale</h5>{x.rationale || "–"}</div>
            </div>
            {x.experiment ? (
              <p className={x.experiment.improved ? "good-text" : "warn-text"}>Experiment: skill only {Math.round((x.experiment.baseline.mean_score ?? 0) * 100)}% →
                with principle {Math.round((x.experiment.with_principle.mean_score ?? 0) * 100)}% mean score
                {x.experiment.regressions?.length ? ` · ${x.experiment.regressions.length} regression(s)` : ""}</p>
            ) : <p className="muted small">No experiment yet.</p>}
            {x.status === "candidate" && <>
              <div className="row">
                <select value={skill} onChange={(e) => setSkill(e.target.value)}>
                  <option value="">experiment on skill…</option>
                  {skills.data?.filter((s) => s.active_version).map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
                </select>
                <button disabled={busy || !skill} onClick={async () => {
                  const r = await run(() => api.post(`/principle-versions/${x.version_id}/experiment`, { skill_id: skill }), "Experiment queued");
                  if (r) go({ section: "studio", id: r.id });
                }}>Run experiment</button>
              </div>
              <DecisionForm busy={busy} extra={[{ key: "scope_note", label: "Scope note (for limited approval)" }]}
                options={[{ value: "approve", label: "Approve", tone: "good" }, { value: "limit", label: "Approve limited" }, { value: "reject", label: "Reject", tone: "bad" }]}
                onSubmit={(decision, rationale, e) => run(() => api.post(`/principle-versions/${x.version_id}/review`, { decision, rationale, scope_note: e.scope_note ?? "" }), "Recorded").then(list.reload)} />
            </>}
            {["approved", "limited"].includes(x.status) && <DecisionForm busy={busy} options={[{ value: "retire", label: "Retire", tone: "bad" }]}
              onSubmit={(decision, rationale) => run(() => api.post(`/principle-versions/${x.version_id}/review`, { decision, rationale }), "Retired").then(list.reload)} />}
          </div>
        </article>
      ))}
      {list.data?.length === 0 && <div className="card"><Empty>No principles yet.</Empty></div>}
    </div>
  );
}
