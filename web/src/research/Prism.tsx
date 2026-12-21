import { type ReactNode, useEffect, useLayoutEffect, useRef, useState } from "react";
import { rayColor } from "./model";

/** Width of an element, kept current. 0 until it has been measured. */
export function useWidth<T extends HTMLElement>() {
  const ref = useRef<T>(null);
  const [w, setW] = useState(0);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const read = () => setW(Math.round(el.getBoundingClientRect().width));
    read();
    const ro = new ResizeObserver(read);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  return [ref, w] as const;
}

export function useNarrow(px = 1000) {
  const q = `(max-width: ${px}px)`;
  const [narrow, set] = useState(() => window.matchMedia(q).matches);
  useEffect(() => {
    const m = window.matchMedia(q), f = () => set(m.matches);
    m.addEventListener("change", f);
    return () => m.removeEventListener("change", f);
  }, [q]);
  return narrow;
}

export type Ray = {
  key: string; color: string; y: number;
  /** open: hollow end; solid: filled end; none: no marker */
  end?: "open" | "solid" | "none";
  strong?: boolean; faint?: boolean; live?: boolean; dead?: boolean; dashed?: boolean;
  /** where the line goes on after its marker */
  out?: number;
  size?: number;
};

/** One of the owner's notes as light: how much of the way to the prism it has come (0 to 1). */
export type NoteBeam = { reach: number; moving?: boolean };
// Where each note starts, below the question. The first is lowest, next to its words; later ones fill the fan.
const SLOTS = [50, 35, 20, 42, 27, 13];

function NoteBeams({ beams, x, y, scale = 1 }: { beams?: NoteBeam[]; x: number; y: number; scale?: number }) {
  return <>{beams?.map((b, i) => {
    const d = `M0 ${(y + 28 * scale + (SLOTS[i] ?? 50 - ((i * 7) % 43)) * scale).toFixed(1)} L${x.toFixed(1)} ${y.toFixed(1)}`;
    // Keyed by place, not by note: the beam you were writing is the one that then goes in.
    return <g key={i}><path className="note-beam" d={d} pathLength={1} style={{ strokeDashoffset: 1 - b.reach }} />
      {b.moving && <path className="photon" d={d} pathLength={1} />}</g>;
  })}</>;
}

export const PRISM = { top: 270, height: 190, half: 102 };
const EXIT = 114; // how far down the left face the beam enters

/** Where the top ray is at height y, so headings can stay clear of it. */
export function clearWidth(cx: number, endX: number, firstY: number, n: number, atY: number): number {
  const [ex, ey] = exitPoint(cx, 0, n);
  const y = Math.min(atY, ey);
  return ex + (endX - ex) * ((ey - y) / Math.max(1, ey - firstY));
}

function exitPoint(cx: number, i: number, n: number): [number, number] {
  const spread = Math.min(104, 15 * n), k = n > 1 ? i / (n - 1) : 0.5;
  const ey = PRISM.top + EXIT + (k - 0.5) * spread;
  return [cx + PRISM.half * ((ey - PRISM.top) / PRISM.height), ey];
}

/** One question in, one line per agent, page or finding out. Decorative: the same facts are in the list beside it. */
export function PrismSvg({ width, height, cx, endX, rays, beam = true, map, fill, notes, flash, children }: {
  width: number; height: number; cx: number; endX: number; rays: Ray[]; beam?: boolean; map?: boolean;
  /** Line width that closes the gaps between lines, so many of them read as one sheet of light. */
  fill?: number; notes?: NoteBeam[];
  /** Changes when something reaches the prism that should light it up once. */
  flash?: string | null; children?: ReactNode;
}) {
  const entryY = PRISM.top + EXIT, entryX = cx - PRISM.half * (EXIT / PRISM.height);
  const path = (r: Ray, i: number) => {
    const [ex, ey] = exitPoint(cx, i, rays.length);
    return `M${entryX.toFixed(1)} ${entryY} L${ex.toFixed(1)} ${ey.toFixed(1)} L${endX - (r.size ?? 9)} ${r.y.toFixed(1)}`;
  };
  // In a sheet of light the line you follow would drown among its neighbours, so it is drawn again on top, in ink.
  const top = fill ? rays.findIndex((r) => r.strong) : -1;
  return (
    <svg className={`fan${map ? " map" : ""}${fill ? " sheet" : ""}`} width={width} height={height} viewBox={`0 0 ${width} ${height}`} aria-hidden="true"
      style={fill ? { "--fill": `${fill.toFixed(2)}px` } as React.CSSProperties : undefined}>
      {beam && <path className="beam" d={`M0 ${entryY + 28} L${entryX} ${entryY}`} />}
      <NoteBeams beams={notes} x={entryX} y={entryY} />
      {rays.map((r, i) => {
        const s = r.size ?? 9, d = path(r, i);
        const cls = `ray${r.strong ? " strong" : ""}${r.faint ? " faint" : ""}`;
        return (
          <g key={r.key} className={cls} style={{ color: r.color }}>
            <path className={`line${r.dashed ? " dashed" : ""}`} d={d} pathLength={r.dashed ? undefined : 1} />
            {r.live && !fill && <path className="photon" d={d} pathLength={1} />}
            {r.out !== undefined && <path className="out" d={`M${endX + s} ${r.y.toFixed(1)} H${r.out}`} />}
            {r.end !== "none" && <path className={`tip ${r.end ?? "open"}`}
              d={`M${endX - s} ${(r.y - s * 0.85).toFixed(1)} h${s * 2} l${-s} ${(s * 1.7).toFixed(1)} Z`} />}
          </g>
        );
      })}
      {top >= 0 && <g className="followed" style={{ color: rays[top].color }}>
        <path className="halo" d={path(rays[top], top)} /><path className="ink" d={path(rays[top], top)} />
        {rays[top].live && <path className="photon" d={path(rays[top], top)} pathLength={1} />}</g>}
      {flash && <path key={flash} className="glow" d={`M${cx} ${PRISM.top} l${PRISM.half} ${PRISM.height} h${-PRISM.half * 2} Z`} />}
      <path className="prism-mid" d={`M${cx} ${PRISM.top} V${PRISM.top + PRISM.height}`} />
      <path className="prism" d={`M${cx} ${PRISM.top} l${PRISM.half} ${PRISM.height} h${-PRISM.half * 2} Z`} />
      {children}
    </svg>
  );
}

/** The prism as a band: the fan runs off the right edge. Used where a question has not been split yet, and on phones. */
export function PrismBand({ colors, height, live, notes }: { colors: string[]; height: number; live?: boolean; notes?: NoteBeam[] }) {
  const [ref, w] = useWidth<HTMLDivElement>();
  const h = height * 0.84, half = h * 0.54, top = height * 0.06, cx = w < 700 ? w * 0.36 : w * 0.45;
  const ey0 = top + h * 0.57, ex0 = cx - half * 0.57, n = colors.length;
  return (
    <div className="band" ref={ref} style={{ height }} aria-hidden="true">
      {w > 0 && (
        <svg className={`fan${n > height / 3 ? " bright" : ""}`} width={w} height={height} viewBox={`0 0 ${w} ${height}`}>
          <path className="beam" d={`M0 ${ey0 + w * 0.02} L${ex0} ${ey0}`} />
          <NoteBeams beams={notes} x={ex0} y={ey0} scale={(height - ey0 - 4) / 78} />
          {colors.map((c, i) => {
            const k = n > 1 ? i / (n - 1) : 0.5, spread = Math.min(h * 0.3, n * 6);
            const ey = ey0 + (k - 0.5) * spread, ex = cx + half * ((ey - top) / h);
            const y = n > 1 ? 4 + k * (height - 8) : ey0 + 6;
            const d = `M${ex0} ${ey0} L${ex.toFixed(1)} ${ey.toFixed(1)} L${w} ${y.toFixed(1)}`;
            return <g key={`${n}-${i}`} className="ray" style={{ color: c }}>
              <path className="line" d={d} pathLength={1} style={{ animationDelay: `${Math.min(i * 12, 400)}ms` }} />
              {live && <path className="photon" d={d} pathLength={1} style={{ animationDelay: `${-i * 370}ms` }} />}</g>;
          })}
          <path className="prism-mid" d={`M${cx} ${top} V${top + h}`} />
          <path className="prism" d={`M${cx} ${top} l${half} ${h} h${-half * 2} Z`} />
        </svg>
      )}
    </div>
  );
}

export const spectrum = (n: number) => Array.from({ length: n }, (_, i) => rayColor(n > 1 ? i / (n - 1) : 0.9));

/** A question or headline, set as large as its length allows, and no taller than ``room`` px in the width it has. */
export function Headline({ text, big = 50, width, room = 165 }: { text: string; big?: number; width?: number; room?: number }) {
  const n = text.length;
  const set = n <= 48 ? big : n <= 80 ? big * 0.74 : n <= 120 ? big * 0.58 : big * 0.48;
  const word = Math.max(1, ...text.split(/\s+/).map((w) => w.length));
  const size = width ? Math.max(20, Math.min(set, Math.sqrt((room * width) / (n * 0.6)), width / (word * 0.58))) : set;
  return <h1 className="r-title" style={{ "--size": `${Math.floor(size)}px` } as React.CSSProperties}>{text}</h1>;
}
