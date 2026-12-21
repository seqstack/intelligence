import type { Row } from "../api";
import { caseName } from "./Reports";

/** One version's tests as a row of squares. The tests that have to pass come first, then a gap. */
export function Strip({ name, k, cases, must, now, over = false }: { name: string; k: "old" | "new"; cases: Row[]; must: number; now: number; over?: boolean }) {
  const tested = cases.filter((c) => c[k] !== null).length, passed = cases.filter((c) => c[k]).length;
  return (
    <div className="strip">
      <span className="who">{name}</span>
      <div className="ticks" role="img" aria-label={tested ? `${name}: ${passed} of ${over ? cases.length : tested} passed` : `${name}: not tested yet`}>
        {cases.map((c, i) => <i key={c.id} title={caseName(c.name)} className={`${c[k] === null ? i === now ? "now" : "" : c[k] ? "pass" : "miss"}${i === must && must ? " gap" : ""}`} />)}
      </div>
      <span className="score">{over ? `${passed} of ${cases.length}` : tested || now >= 0 ? passed : ""}</span>
    </div>
  );
}
