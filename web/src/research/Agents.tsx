import { type ReactNode, useState } from "react";
import { clock } from "../live";
import { type Agent, agentColor, type Moment, type RunNote, type Step } from "./model";
import { clearWidth, type NoteBeam, PrismBand, PrismSvg, type Ray, useNarrow, useWidth } from "./Prism";
import { Foot, STAGE_H } from "./FanList";

const PAD = 40;

/** Several agents at once: one line each, and on it when they searched (up), read (down) and waited (dotted).
    The rows shrink as agents join, down to one line each; after that the stage grows. */
export function AgentStage({ agents, moments, steps, t, end, pick, onPick, live, head, foot, beams, flash, notes = [] }: {
  agents: Agent[]; moments: Moment[]; steps: Map<string, Step[]>; t: number; end: number; pick: string | null;
  onPick: (id: string) => void; live: boolean; head: (width: number | undefined) => ReactNode; foot: ReactNode;
  beams?: NoteBeam[]; flash?: string | null; notes?: RunNote[];
}) {
  const [footH, setFootH] = useState(0);
  const [ref, w] = useWidth<HTMLElement>();
  const narrow = useNarrow();
  const n = agents.length, color = (i: number) => agentColor(i, n);
  if (narrow) return (
    <section ref={ref} className="stage narrow">
      {head(undefined)}
      <PrismBand colors={agents.filter((_, i) => moments[i].begun).map((a) => color(agents.indexOf(a)))} height={120} live={live} notes={beams} />
      {foot}
      <ul className="agent-cards" aria-label="Agents">{agents.map((a, i) => (
        <li key={a.id}><button type="button" aria-pressed={pick === a.id} className={moments[i].begun ? "" : "later"} onClick={() => onPick(a.id)}>
          <span className="agent-top"><b style={{ color: color(i) }}>{a.name}</b><span>{moments[i].label}</span></span>
          <Track a={a} t={t} end={end} color={color(i)} />
          {n <= 8 && moments[i].say && <span className="agent-say">{moments[i].say}</span>}
        </button></li>))}</ul>
    </section>
  );

  const rowH = Math.max(26, Math.min(138, STAGE_H / n)), H = Math.max(STAGE_H, rowH * n + 8);
  const size = rowH >= 108 ? "tall" : rowH >= 48 ? "mid" : "slim";
  const top = Math.max(0, (H - rowH * n) / 2);
  const lineY = (i: number) => top + i * rowH + (size === "tall" ? 54 : size === "mid" ? rowH / 2 + 13 : rowH / 2);
  const cx = w * 0.215, listX = w * 0.435, endX = listX - 26;
  const nameW = Math.max(180, Math.min(270, w * 0.19));
  const x0 = size === "slim" ? listX + nameW + 12 : listX, x1 = w - PAD - (size === "slim" ? 124 : 0);
  const X = (s: number) => x0 + (Math.min(s, end) / Math.max(1, end)) * (x1 - x0);
  const rays: Ray[] = agents.map((a, i) => {
    const m = moments[i];
    return { key: a.id, color: color(i), y: lineY(i), size: size === "tall" ? 11 : size === "mid" ? 9 : 7, end: m.done ? "solid" : "open",
      faint: pick !== null && pick !== a.id, strong: pick === a.id, live: live && m.busy };
  });
  const shown = rays.filter((_, i) => moments[i].begun);
  return (
    <section ref={ref} className={`stage agents-${size}`} style={{ height: Math.max(H, 494 + footH) }}>
      {w > 0 && <>
        <PrismSvg width={w} height={H} cx={cx} endX={endX} rays={shown} notes={beams} flash={flash}>
          {agents.map((a, i) => moments[i].begun && (
            <Line key={a.id} a={a} y={lineY(i)} t={t} X={X} from={endX + 12} slim={size === "slim"} color={color(i)} steps={steps.get(a.id) ?? []}
              faint={pick !== null && pick !== a.id} busy={live && moments[i].busy} notes={a.id === "main" ? notes : []} />))}
        </PrismSvg>
        {head(Math.min(440, clearWidth(cx, endX, lineY(0), Math.max(1, shown.length), 262) - 64))}
        <Foot onHeight={setFootH} style={{ top: 484, width: cx + 30 }}>{foot}</Foot>
        <ul className="agent-rows" aria-label="Agents" style={{ left: listX, top }}>
          {agents.map((a, i) => (
            <li key={a.id} style={{ height: rowH }} className={`${pick === a.id ? "on" : ""}${pick !== null && pick !== a.id ? " dim" : ""}${moments[i].begun ? "" : " later"}`}>
              <button type="button" aria-pressed={pick === a.id} onClick={() => onPick(a.id)} title={size === "slim" ? `${a.role}: ${a.name}` : undefined}>
                <span className="agent-top">
                  <b className="nm" style={{ color: color(i), width: size === "slim" ? nameW : undefined }}>{a.name}</b>
                  {size !== "slim" && <span className="brief">{a.brief || a.role}</span>}
                  <span className="state">{moments[i].label}</span>
                </span>
                {size === "tall" && <span className="agent-say">{moments[i].say}</span>}
                {size !== "tall" && <span className="sr-only">{moments[i].say}</span>}
              </button>
            </li>))}
        </ul>
      </>}
    </section>
  );
}

function Line({ a, y, t, X, from, slim, color, steps, faint, busy, notes }: {
  a: Agent; y: number; t: number; X: (s: number) => number; from: number; slim: boolean; color: string; steps: Step[]; faint: boolean; busy: boolean; notes: RunNote[];
}) {
  const stop = a.to === null ? t : Math.min(t, a.to);
  const waits = a.waits.map(([f, to]) => [f, Math.min(to ?? t, t)] as const).filter(([f, to]) => to > f);
  const solid: [number, number][] = [];
  let at = a.from;
  for (const [f, to] of waits) { if (f > at) solid.push([at, f]); at = to; }
  if (stop > at) solid.push([at, stop]);
  const seg = (xs: readonly (readonly [number, number])[]) => xs.map(([p, q]) => `M${X(p).toFixed(1)} ${y} H${X(q).toFixed(1)}`).join(" ");
  const marks = (kind: string) => steps.filter((s) => s.t <= t && s.kind === kind && !s.error).map((s) =>
    `M${X(s.t).toFixed(1)} ${slim ? y - 5 : kind === "search" ? y - 3 : y + 3} v${slim ? (kind === "search" ? 5 : 10) : kind === "search" ? -8 : 13}`).join(" ");
  return (
    <g className={`track${faint ? " faint" : ""}`} style={{ color }}>
      {!slim && <path className="lead-in" d={`M${from} ${y} H${X(a.from).toFixed(1)}`} />}
      <path className="span" d={seg(solid)} />
      <path className="idle" d={seg(waits)} />
      <path className="m search" d={marks("search")} />
      <path className="m read" d={marks("read")} />
      {notes.filter((n) => !n.with_request && n.status !== "missed").map((n) => <path key={n.id} className={`said${n.status === "read" ? " read" : ""}`}
        d={`M${X(Math.max(a.from, Math.min(t, n.read_t !== null && n.status === "read" ? n.read_t : n.t))).toFixed(1)} ${y - 7.5} l7.5 7.5 l-7.5 7.5 l-7.5 -7.5 Z`}>
        <title>{`Your note${n.status === "read" && n.read_t !== null ? `, read at ${clock(n.read_t)}` : ", on its way"}: “${n.text}”${n.reply ? `\n\n${a.name}: ${n.reply}` : ""}`}</title></path>)}
      {busy && <circle className="head" cx={X(stop)} cy={y} r={slim ? 4 : 5.5} />}
    </g>
  );
}

function Track({ a, t, end, color }: { a: Agent; t: number; end: number; color: string }) {
  const pc = (s: number) => `${(Math.min(s, end) / Math.max(1, end)) * 100}%`;
  const stop = a.to === null ? t : Math.min(t, a.to);
  return <span className="agent-track" aria-hidden="true">{stop > a.from &&
    <i style={{ left: pc(a.from), right: `calc(100% - ${pc(stop)})`, background: color }} />}</span>;
}
