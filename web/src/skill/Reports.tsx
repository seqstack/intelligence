import { api, type Row } from "../api";
import { Empty, Markdown, Modal, useLoad } from "../ui";

/** A test's name as words: agents write some as identifiers. */
export function caseName(n: string): string {
  const t = n.includes(" ") ? n : n.replace(/[_-]+/g, " ");
  return /^[a-z]{2,3}:/.test(t) ? t.replace(/^[a-z]+/, (x) => x.toUpperCase()) : t.charAt(0).toUpperCase() + t.slice(1);
}

/** Both full reports on one test, with what each of them missed. */
export function TestReports({ runId, caseId, names, onClose }: { runId: string; caseId: string; names: { old: string; new: string }; onClose: () => void }) {
  const r = useLoad(() => api.get(`/eval-runs/${runId}`), [runId]);
  const rows = (r.data?.results ?? []).filter((x: Row) => x.case_id === caseId && x.trial === 1);
  const of = (variant: string, name: string) => {
    const x = rows.find((y: Row) => y.variant === variant);
    const missed = (x?.checks ?? []).filter((c: Row) => !c.met);
    return x && (
      <section>
        <h4>{name} <span className={x.passed ? "good-text" : "bad-text"}>{x.passed ? "passed" : "did not pass"}</span></h4>
        {missed.length > 0 && <ul className="missed">{missed.map((c: Row, i: number) => (
          <li key={i}>{c.type === "must_include" ? `Does not mention "${c.item}"` : c.type === "must_not_include" ? `Says "${c.item}", which it must not` : <>{c.item}{c.reason && <span>{c.reason}</span>}</>}</li>))}</ul>}
        <Markdown text={x.output} />
      </section>);
  };
  return (
    <Modal wide title={rows[0] ? caseName(rows[0].case_name) : "Both reports"} onClose={onClose}>
      {!r.data ? <Empty>{r.error ?? "Loading…"}</Empty> : <>
        <details className="task"><summary>The task both were given</summary><pre className="prompt small" tabIndex={0}>{rows[0]?.case_input}</pre></details>
        <div className="two-reports">{of("baseline", names.old)}{of("candidate", names.new)}</div></>}
    </Modal>
  );
}

export function RunReport({ run, onClose }: { run: Row; onClose: () => void }) {
  return (
    <Modal wide title={`Version ${run.version}'s report`} onClose={onClose}>
      <details className="task"><summary>The task it was given</summary><pre className="prompt small" tabIndex={0}>{run.input}</pre></details>
      <Markdown text={run.output ?? ""} />
    </Modal>
  );
}
