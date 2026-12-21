import { useLayoutEffect, useRef, useState } from "react";
import type { Row } from "../api";

/** Words reports use for how serious something is. */
export function tone(word: string): "bad" | "warn" | "good" | "" {
  const w = word.toLowerCase();
  if (/^(not|no) (blocking|critical|problem)/.test(w) || /^(pass|ok|good|supported)/.test(w)) return "good";
  if (/block|critical|error|severe|fail|high|reject/.test(w)) return "bad";
  return /warn|medium|caution|minor|moderate/.test(w) ? "warn" : "";
}

/** Report lines often start in lower case after their label. */
const upper = (t: string) => /^[a-z]+[ ,(]/.test(t) ? t[0].toUpperCase() + t.slice(1) : t;

/** A verdict such as "BLOCKING — 2 problems" reads as a word in its colour and the rest. */
function Lead({ text }: { text: string }) {
  const m = /^([A-Z][A-Z ]{3,24}?)\s*[—–:,.-]\s*(.+)$/.exec(text);
  if (!m) return <>{upper(text)}</>;
  return <><b className={tone(m[1])}>{m[1][0] + m[1].slice(1).toLowerCase()}:</b> {m[2]}</>;
}

type Part = { label: string; text: string; group: string; kind: string; tag: string };
type Line = { i: number; j: number; a: number; b: number };
const GAP = 128, IN = 16, OUT = 110;

/** The same report in two layouts. A line joins each part to where it stands in the other one. */
export function Compare({ data, oldName, newName }: { data: Row; oldName: string; newName: string }) {
  const [side, setSide] = useState<"old" | "new">("new");
  const [hot, setHot] = useState<number | null>(null);
  const box = useRef<HTMLDivElement>(null);
  const [lines, setLines] = useState<Line[]>([]);
  const [height, setHeight] = useState(0);
  const pairs = data.pairs as [number, number][], key = JSON.stringify(pairs);

  // Rows are as tall as their text, so the lines are measured, and again whenever the width or the font changes.
  useLayoutEffect(() => {
    const el = box.current;
    if (!el) return;
    const measure = () => {
      const top = el.getBoundingClientRect().top;
      const mid = (s: string, n: number) => {
        const r = el.querySelector(`[data-part="${s}${n}"]`)?.getBoundingClientRect();
        return r && r.height ? Math.round(r.top - top + r.height / 2) : null;
      };
      setHeight(Math.round(el.getBoundingClientRect().height));
      setLines(pairs.flatMap(([i, j]) => {
        const a = mid("old", i), b = mid("new", j);
        return a === null || b === null ? [] : [{ i, j, a, b }];
      }));
    };
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    el.querySelectorAll("[data-part]").forEach((x) => ro.observe(x));
    return () => ro.disconnect();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, data]);

  const severity = (l: Line) => tone((data.old[l.i] as Part).tag || (data.new[l.j] as Part).tag || (data.new[l.j] as Part).group);
  const pairOf = (s: "old" | "new", n: number) => pairs.findIndex((p) => p[s === "old" ? 0 : 1] === n);
  const column = (s: "old" | "new", name: string, note: string) => (
    <div className={`cmp-col${side === s ? "" : " off"}`}>
      <h3>{name} <span>{note}</span></h3>
      <ul onMouseLeave={() => setHot(null)}>
        {(data[s] as Part[]).map((p, n, all) => {
          const at = pairOf(s, n), big = s === "new" && n === 0 && p.kind === "line" && p.text.length <= 60;
          const sev = tone(p.tag || p.group);
          return [
            p.group && p.group !== all[n - 1]?.group && <li key={`g${n}`} className={`cmp-group ${tone(p.group)}`}>{p.group}</li>,
            <li key={n} data-part={`${s}${n}`} className={`cmp-part k-${p.kind}${big ? " big" : ""}${hot !== null && hot !== at ? " dim" : ""}`}
              onMouseEnter={() => setHot(at < 0 ? null : at)}>
              {p.label && <b className="lb">{p.kind === "row" && <i className={`sev ${sev}`} aria-hidden="true" />}<span>{p.label}</span></b>}
              <span className="tx"><span title={p.kind === "row" ? p.text : undefined}>{big ? <Lead text={p.text} /> : upper(p.text)}</span></span>
              {p.tag && <span className="tag">{p.tag}</span>}
            </li>,
          ];
        })}
      </ul>
    </div>
  );
  return (
    <>
      <div className="segmented cmp-switch" role="group" aria-label="Version shown">
        <button className={side === "old" ? "on" : ""} aria-pressed={side === "old"} onClick={() => setSide("old")}>{oldName}</button>
        <button className={side === "new" ? "on" : ""} aria-pressed={side === "new"} onClick={() => setSide("new")}>{newName}</button>
      </div>
      <div className="cmp" ref={box}>
        {column("old", oldName, "in use")}
        <svg className="cmp-lines" aria-hidden="true" width={GAP} height={height} viewBox={`0 0 ${GAP} ${height || 1}`}>
          {[...lines].sort((x, y) => Number(x.j === 0) - Number(y.j === 0)).map((l) => {
            const first = l.j === 0 && l.i !== 0; // what moved to the top is the point of the new layout
            const n = pairs.findIndex((p) => p[0] === l.i);
            return (
              <g key={l.i} className={`${first ? "first" : severity(l)}${hot !== null && hot !== n ? " dim" : ""}`}>
                <path d={`M${IN} ${l.a}C64 ${l.a} 64 ${l.b} ${OUT} ${l.b}`} />
                <circle cx={IN} cy={l.a} r="3" /><circle cx={OUT} cy={l.b} r={first ? 4.5 : 3} />
              </g>);
          })}
        </svg>
        {column("new", newName, "proposed")}
      </div>
    </>
  );
}

type Piece = [string, boolean];
const FEW = 5;

/** What the instructions said and what they say now. Only the words that changed are marked. */
export function WasNow({ changes, oldName, newName }: { changes: Row[]; oldName: string; newName: string }) {
  const [all, setAll] = useState(false);
  // What may change a result comes first; new wording and layout rules follow in reading order.
  const sorted = [...changes.filter((c) => c.rule), ...changes.filter((c) => !c.rule)];
  const shown = all || sorted.length <= FEW + 1 ? sorted : sorted.slice(0, FEW);
  const text = (p: Piece[] | null, Tag: "del" | "ins", none: string) => p
    ? p.map(([t, changed], i) => <span key={i}>{i > 0 && " "}{changed ? <Tag>{t}</Tag> : t}</span>)
    : <span className="none">{none}</span>;
  return (
    <>
      <table className="wasnow">
        <thead><tr><th scope="col">Part</th><th scope="col">Was <span>{oldName}</span></th><th scope="col">Now <span>{newName}</span></th></tr></thead>
        <tbody>{shown.map((c, i) => (
          <tr key={i}>
            <th scope="row">{c.section || "Introduction"}{c.rule && <span className="rule">Can change results</span>}</th>
            <td data-label="Was"><div>{text(c.was, "del", "Nothing on this")}</div></td>
            <td data-label="Now"><div>{text(c.now, "ins", "Removed")}</div></td>
          </tr>))}</tbody>
      </table>
      {shown.length < sorted.length && <button className="link-button" onClick={() => setAll(true)}>Show all {sorted.length} changes</button>}
    </>
  );
}
