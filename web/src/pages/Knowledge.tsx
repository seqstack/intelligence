import { useState } from "react";
import { api, type Row } from "../api";
import { go, type PageProps } from "../App";
import { Badge, Empty, Tabs, Tagged, useLoad, When } from "../ui";
import { ClaimTrail } from "./Claim";

export default function Knowledge({ ws, id }: PageProps) {
  const [q, setQ] = useState("");
  const [all, setAll] = useState(false);
  const [tab, setTab] = useState("claims");
  const claims = useLoad(() => api.get<Row[]>(`/workspaces/${ws.id}/claims?all=${all}${q ? `&q=${encodeURIComponent(q)}` : ""}`), [ws.id, q, all]);
  return (
    <div className={`workbench two${id ? " has-detail" : ""}`}>
      <aside className="panel list">
        <div className="panel-head">{id ? <h2 className="panel-title">Knowledge</h2> : <h1 className="panel-title">Knowledge</h1>}</div>
        <Tabs value={tab} onChange={setTab} tabs={[["claims", "Claims"], ["sources", "Sources"]]} />
        {tab === "claims" ? (
          <>
            <input className="search" placeholder="Search claims…" value={q} onChange={(e) => setQ(e.target.value)} />
            <label className="inline small muted" style={{ margin: "8px 6px" }}><input type="checkbox" checked={all} onChange={(e) => setAll(e.target.checked)} /> include withdrawn</label>
            <ul className="joblist">
              {claims.data?.map((c) => (
                <li key={c.id} className={c.id === id ? "active" : ""} onClick={() => go({ section: "knowledge", id: c.id })}>
                  <div className="title"><Tagged text={c.statement} /></div>
                  <div className="meta"><Badge>{c.status}</Badge> v{c.version} · {c.evidence_count} {Number(c.evidence_count) === 1 ? "source" : "sources"}
                    {c.challenges > 0 && <Badge tone="bad">{c.challenges} challenging</Badge>}
                    <span className="grow" /><When at={c.recorded_at} /></div>
                </li>
              ))}
              {claims.data?.length === 0 && <Empty>No claims yet. Research a question; verified findings become claims.</Empty>}
            </ul>
          </>
        ) : <Sources ws={ws} />}
      </aside>
      {id && <a className="back-link" href={`#/${ws.id}/knowledge`}>← All claims</a>}
      {id ? <ClaimTrail key={id} id={id} /> : <div className="panel"><Empty>Select a claim to see its evidence, versions and the skills that depend on it.</Empty></div>}
    </div>
  );
}

function Sources({ ws }: { ws: Row }) {
  const s = useLoad(() => api.get<Row[]>(`/workspaces/${ws.id}/sources`), [ws.id]);
  return (
    <ul className="sources">
      {s.data?.map((x) => (
        <li key={x.id}>
          <a href={x.url} target="_blank" rel="noreferrer">{x.domain}</a> <Badge tone="muted">{x.source_type}</Badge>
          <div className="small muted">{x.url}</div>
          <div className="small">{x.claim_links} claim links · {x.finding_links} finding links</div>
        </li>
      ))}
    </ul>
  );
}

export function Decisions({ rows }: { rows: Row[] }) {
  if (!rows?.length) return <Empty>No decisions recorded.</Empty>;
  return (
    <ol className="history">{rows.map((d) => (
      <li key={d.id}><Badge tone={d.decision === "rejected" || d.decision === "withdrawn" ? "bad" : d.decision === "no_change" ? "muted" : "good"}>{d.decision}</Badge>{" "}
        {d.summary} <When at={d.decided_at} /> <span className="muted small">by {d.decided_by}</span>
        {d.rationale && <div className="small">{d.rationale}</div>}
        {d.evidence && Object.entries(d.evidence).filter(([, v]) => Array.isArray(v) && v.length).length > 0 && (
          <div className="small muted">evidence: {Object.entries(d.evidence).filter(([, v]) => Array.isArray(v) && (v as unknown[]).length)
            .map(([k, v]) => `${(v as unknown[]).length} ${k}`).join(", ")}</div>)}
      </li>))}</ol>
  );
}
