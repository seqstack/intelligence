import { useState } from "react";
import { api, type Row } from "../api";
import type { PageProps } from "../App";
import { Badge, Empty, PageHead, Section, useAction, useLoad, When } from "../ui";

const FIELDS: [string, string][] = [["title", "Title"], ["task_intent", "Task / intent"], ["observation", "Observation"],
  ["outcome", "Outcome"], ["feedback", "Feedback / lesson"]];

export default function Memory({ ws, reloadWs }: PageProps) {
  const [q, setQ] = useState("");
  const mems = useLoad(() => api.get<Row[]>(`/workspaces/${ws.id}/memories${q ? `?q=${encodeURIComponent(q)}` : ""}`), [ws.id, q]);
  const wsd = useLoad(() => api.get(`/workspaces/${ws.id}`), [ws.id]);
  const [editing, setEditing] = useState<Row | null>(null);
  const { run, busy } = useAction();
  const pending = (wsd.data?.seed_context ?? []).filter((c: Row) => c.consent === "pending");
  return (
    <div className="page narrow">
      <PageHead title="Memory" sub={<>Experience from using the app: your feedback, corrections and observations.
        Memories stay in this workspace. A correction creates a new record; deleting keeps only a tombstone.</>}
        actions={<button className="primary" onClick={() => setEditing({ provenance: "user_reported" })}>Add a memory</button>} />
      {pending.map((c: Row) => (
        <div key={c.id} className="card">
          <h3>Use your earlier notes?</h3>
          <p className="muted small" style={{ margin: "4px 0 0" }}>Notes you shared before this workspace existed. If you agree, they
            become a private memory. They are never treated as evidence.</p>
          <blockquote>{c.text}</blockquote>
          <div className="row">
            <button className="good" disabled={busy} onClick={() => run(() => api.post(`/seed-context/${c.id}/consent`, { grant: true }), "Imported as memory").then(() => { wsd.reload(); mems.reload(); reloadWs(); })}>Use it</button>
            <button disabled={busy} onClick={() => run(() => api.post(`/seed-context/${c.id}/consent`, { grant: false }), "Declined").then(() => { wsd.reload(); reloadWs(); })}>Decline</button>
          </div>
        </div>
      ))}
      {editing && (
        <div className="card"><Section title={editing.id ? "Correct memory (creates a new version)" : "New memory"}>
          <div className="form">
            {FIELDS.map(([k, label]) => k === "title"
              ? <input key={k} placeholder={label} value={editing[k] ?? ""} onChange={(e) => setEditing({ ...editing, [k]: e.target.value })} />
              : <textarea key={k} rows={2} placeholder={label} value={editing[k] ?? ""} onChange={(e) => setEditing({ ...editing, [k]: e.target.value })} />)}
            {!editing.id && <select value={editing.provenance} onChange={(e) => setEditing({ ...editing, provenance: e.target.value })}>
              <option value="user_reported">user reported</option><option value="synthetic">synthetic (test data)</option></select>}
            <div className="row">
              <button className="primary" disabled={busy || !editing.title} onClick={() => {
                const body = Object.fromEntries(FIELDS.map(([k]) => [k, editing[k] ?? ""]));
                run(() => editing.id ? api.patch(`/memories/${editing.id}`, body) : api.post(`/workspaces/${ws.id}/memories`, { ...body, provenance: editing.provenance }), "Saved")
                  .then(() => { setEditing(null); mems.reload(); });
              }}>Save</button>
              <button onClick={() => setEditing(null)}>Cancel</button>
            </div>
          </div>
        </Section></div>
      )}
      <div className="card">
      <input className="search" placeholder="Recall memories…" value={q} onChange={(e) => setQ(e.target.value)} />
      <ul className="memories">
        {mems.data?.map((m) => (
          <li key={m.id}>
            <div className="row"><b>{m.title}</b> <Badge>{m.provenance}</Badge> {m.outcome && <Badge tone="muted">{m.outcome}</Badge>}
              <span className="grow" /><When at={m.created_at} />
              <button className="ghost small" onClick={() => setEditing(m)}>Correct</button>
              <button className="ghost small bad" disabled={busy} onClick={() => {
                if (confirm("Delete this memory's content permanently? A tombstone remains.")) run(() => api.del(`/memories/${m.id}`), "Deleted").then(mems.reload);
              }}>Delete</button></div>
            {m.task_intent && <div className="small"><span className="muted">Task:</span> {m.task_intent.slice(0, 300)}</div>}
            {m.observation && <div className="small"><span className="muted">Observed:</span> {m.observation.slice(0, 400)}</div>}
            {m.feedback && <div className="small"><span className="muted">Feedback:</span> {m.feedback}</div>}
          </li>
        ))}
        {mems.data?.length === 0 && <Empty>{q ? "Nothing recalled." : "No memories yet. They come from your feedback on skill runs, or you can add one."}</Empty>}
      </ul>
      </div>
    </div>
  );
}
