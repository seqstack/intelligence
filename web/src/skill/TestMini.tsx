import { useRef, type ReactNode } from "react";
import { api, type Row } from "../api";
import { useLoad } from "../ui";
import { caseName } from "./Reports";
import { Strip } from "./Strip";
import "./skill.css";

const about = (s: number) => s < 90 ? "About a minute left" : `About ${Math.round(s / 60)} minutes left`;

/** A running skill test, small: what is being tested, the step it is on, and the score so far. */
export function TestMini({ j, secs, time, onGo, fallback }: { j: Row; secs: number; time: string; onGo: () => void; fallback: ReactNode }) {
  const last = useRef({ test: -1, step: 0 });
  // Loaded again after each finished test, which is one more square.
  const q = useLoad<Row | null>(async () => {
    const skill = (await api.get(`/jobs/${j.id}`)).input?.skill_id;
    const d = skill ? await api.get<Row | null>(`/skills/${skill}/decision`) : null;
    return d?.test.job?.id === j.id ? { skill, d } : null; // a principle's experiment has no decision to show
  }, [j.id, j.progress?.done]);
  if (q.data === undefined && !q.error) return <div className="tm loading" aria-busy="true" />;
  if (!q.data) return <>{fallback}</>;
  const { d, skill } = q.data, t = d.test;

  const cs = t.cases as Row[], total = cs.length, must = cs.filter((c) => c.critical).length;
  const now = cs.findIndex((c) => c.old === null || c.new === null), done = now < 0 ? total : now;
  const fresh = `Version ${d.version.version}`, old = t.against_version ? `Version ${t.against_version}` : "Without it";
  const steps = [["eval:candidate", `${fresh} answers`], ["eval:baseline", t.against_version ? `${old} answers` : "Claude answers alone"], ["eval:grader", "A grader compares"]];
  // Between two sessions no stage is reported: stay on the last step, or the first one of a new test.
  const said = steps.findIndex(([k]) => k === j.live?.stage);
  const at = said >= 0 ? said : last.current.test === now ? last.current.step : 0;
  last.current = { test: now, step: at };
  const stopping = j.status === "cancel_requested";
  return (
    <div className="tm">
      <div className="tm-head"><b>{stopping ? "Stopping the test" : `Testing ${fresh.toLowerCase()}`}</b><span className="t">{time}</span></div>
      {now >= 0 && !stopping && <div className="tm-now">
        <p><span>Test {now + 1} of {total}</span>{caseName(cs[now].name)}</p>
        <ol>{steps.map(([k, label], i) => <li key={k} className={i === at ? "on" : i < at ? "done" : ""} aria-current={i === at ? "step" : undefined}>{label}</li>)}</ol>
      </div>}
      <div className="strips"><Strip name={old} k="old" cases={cs} must={must} now={now} /><Strip name={fresh} k="new" cases={cs} must={must} now={now} /></div>
      <div className="tm-foot"><a href={`#/${j.workspace_id}/skills/${skill}`} onClick={onGo}>Open the test</a><a href={`#/${j.workspace_id}/studio/${j.id}`} onClick={onGo}>Watch the agent</a>
        {done >= 3 && done < total && !stopping && <span>{about(secs / done * (total - done))}</span>}</div>
    </div>
  );
}
