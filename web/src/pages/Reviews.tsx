import { api, type Row } from "../api";
import type { PageProps } from "../App";
import { Badge, DecisionRow, Empty, PageHead, useAction, useLoad, usePoll } from "../ui";

const KIND_LABEL: Record<string, string> = {
  findings: "Findings to review", skill_candidate: "Skill candidates", evaluation: "Evaluations finished",
  principle_candidate: "Principle candidates", impact: "Knowledge changed under a skill",
  reflection_suggested: "Feedback suggests a reflection", reflection: "Reflections to act on",
  consent: "Consent", maintenance: "Maintenance findings", job_failed: "Failed jobs", report: "Reports from conversations",
};

export default function Reviews({ ws, reloadWs }: PageProps) {
  const items = useLoad(() => api.get<Row[]>(`/inbox?workspace=${ws.id}`), [ws.id]);
  usePoll(items.reload, 15000);
  const { run } = useAction();
  const groups = new Map<string, Row[]>();
  for (const i of items.data ?? []) groups.set(i.kind, [...(groups.get(i.kind) ?? []), i]);
  return (
    <div className="page narrow">
      <PageHead title="Reviews" sub={<>Everything waiting for your decision. Agents propose; only you
        publish knowledge, approve skills and principles, and decide on changes.</>} />
      {[...groups.entries()].map(([kind, rows]) => (
        <section key={kind} className="card review-group">
          <div className="card-head"><h2>{KIND_LABEL[kind] ?? kind}</h2><Badge tone="info">{String(rows.length)}</Badge></div>
          {rows.map((i, n) => (
            <DecisionRow key={i.id} item={i} ws={ws.id} primary={n === 0}
              onDismiss={() => run(() => api.post(`/inbox/${i.id}/dismiss`)).then(() => { items.reload(); reloadWs(); })} />
          ))}
        </section>
      ))}
      {items.data?.length === 0 && <div className="card"><Empty>Nothing is waiting for you.</Empty></div>}
    </div>
  );
}
