import { type CSSProperties, type ReactNode, useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { clearWidth, type NoteBeam, PrismBand, PrismSvg, type Ray, useNarrow, useWidth } from "./Prism";

export type FanRow = Pick<Ray, "color" | "end" | "dead" | "dashed" | "live"> & { key: string; node: ReactNode; label?: string };
export const STAGE_H = 580;

/** What stands under the prism, on the left. It tells the stage how tall it is, so nothing below is covered. */
export function Foot({ onHeight, style, children }: { onHeight: (h: number) => void; style: CSSProperties; children: ReactNode }) {
  const ref = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const ro = new ResizeObserver(() => onHeight(Math.ceil(ref.current?.offsetHeight ?? 0)));
    ro.observe(ref.current!);
    return () => { ro.disconnect(); onHeight(0); };
  }, [onHeight]);
  return <div ref={ref} className="stage-foot" style={{ bottom: "auto", ...style }}>{children}</div>;
}

/** The prism beside a list: one line per row. Past ``cap`` rows the list scrolls and the lines become its map:
    all of them stay in sight, and the ones you are looking at are lit. */
export function FanList({ rows, label, cap, maxRow = 64, minRow = 24, prismAt, listAt, pick, onPick, follow, live, sheet, footBelow, head, foot, detail, empty, beams, flash }: {
  rows: FanRow[]; label: string; cap: number; maxRow?: number; minRow?: number; prismAt: number; listAt: number;
  pick: string | null; onPick: (key: string) => void; follow?: string | null; live?: boolean;
  /** Let the lines close up into one sheet of light once there are enough of them. They all stay lit; a bar beside them marks the rows in sight. */
  sheet?: boolean; footBelow?: boolean;
  head: (width: number | undefined) => ReactNode; foot?: ReactNode; detail?: ReactNode; empty?: ReactNode;
  /** The owner's notes, as light. The foot then stands lower and wider, to leave them room. */
  beams?: NoteBeam[]; flash?: string | null;
}) {
  const [footH, setFootH] = useState(0);
  const [ref, w] = useWidth<HTMLElement>();
  const list = useRef<HTMLUListElement>(null);
  const narrow = useNarrow();
  const [range, setRange] = useState<[number, number]>([0, 0]);
  const n = rows.length, dense = n > cap && !narrow;
  const H = dense ? STAGE_H : Math.max(STAGE_H, n * minRow);
  const rowH = n ? Math.min(maxRow, H / n) : 0, top = (H - rowH * n) / 2;
  const y = (i: number) => dense ? (i + 0.5) * (H / n) : top + (i + 0.5) * rowH;
  const cx = w * prismAt, listX = w * listAt, size = dense ? Math.max(3, Math.min(7, STAGE_H / n / 2.2)) : 9;
  const endX = listX - (dense ? 26 : 52), gap = H / Math.max(1, n), fill = sheet && dense && gap <= 7 ? Math.max(2, gap + 0.6) : undefined;

  const measure = useCallback(() => {
    const el = list.current;
    if (!el) return;
    const kids = [...el.children] as HTMLElement[];
    const a = kids.findIndex((k) => k.offsetTop + k.offsetHeight / 2 > el.scrollTop);
    let b = a;
    while (b + 1 < kids.length && kids[b + 1].offsetTop + kids[b + 1].offsetHeight / 2 < el.scrollTop + el.clientHeight) b++;
    setRange((r) => (r[0] === a && r[1] === b ? r : [a, b]));
  }, []);
  useEffect(() => { if (dense) measure(); }, [dense, n, w, measure]);

  const show = useCallback((key: string | null | undefined) => {
    const el = list.current, i = rows.findIndex((r) => r.key === key);
    const k = el?.children[i] as HTMLElement | undefined;
    if (!el || !k || (k.offsetTop >= el.scrollTop && k.offsetTop + k.offsetHeight <= el.scrollTop + el.clientHeight)) return;
    el.scrollTop = k.offsetTop - el.clientHeight / 2 + k.offsetHeight / 2;
  }, [rows]);
  useEffect(() => { if (dense && follow && !pick) show(follow); }, [dense, follow, pick, show]);

  const rays: Ray[] = rows.map((r, i) => ({
    key: r.key, color: r.color, y: y(i), end: r.end, dashed: r.dashed, live: r.live, size,
    out: r.dead || dense ? undefined : listX - 8, strong: r.key === pick || (!pick && r.key === follow),
    faint: !sheet && r.key !== pick && (dense ? i < range[0] || i > range[1] : false),
  }));
  const items = (
    <ul ref={list} className={`fan-list${dense ? " dense" : ""}`} aria-label={label} onScroll={dense ? measure : undefined}
      style={narrow ? undefined : dense ? { left: listX, height: STAGE_H } : { left: listX, top, height: rowH * n }}>
      {rows.map((r) => (
        <li key={r.key} className={r.key === pick || (!pick && r.key === follow) ? "on" : ""} aria-current={r.key === follow ? "true" : undefined} style={narrow || dense ? undefined : { height: rowH }}>
          <button type="button" aria-pressed={r.key === pick} onClick={() => onPick(r.key)}>{r.node}</button>
          {narrow && r.key === pick && detail}
        </li>
      ))}
    </ul>
  );
  if (narrow) return (
    <section ref={ref} className="stage narrow">
      {head(undefined)}<PrismBand colors={rows.map((r) => r.color)} height={120} live={live} notes={beams} />{foot}{n ? items : empty}
    </section>
  );
  return (
    <section ref={ref} className="stage" style={{ height: Math.max(H, beams?.length ? 494 + footH : 0) }}>
      {w > 0 && <>
        <PrismSvg map={dense && !sheet} fill={fill} width={w} height={H} cx={cx} endX={endX} rays={rays} notes={beams} flash={flash}>
          {sheet && dense && <path className="in-sight" d={`M${endX + 13} ${(range[0] * gap).toFixed(1)} V${((range[1] + 1) * gap).toFixed(1)}`} />}
        </PrismSvg>
        {head(Math.min(w * 0.36, (n ? clearWidth(cx, endX, y(0), n, 262) : listX) - 64))}
        {foot && <Foot onHeight={setFootH} style={beams?.length ? { width: cx + 70, top: 484 } : footBelow ? { maxWidth: cx + 50, top: 474 } : { maxWidth: cx - 102 - 64, top: 424 }}>{foot}</Foot>}
        {dense && <div className="fan-map" aria-hidden="true" style={{ left: endX - 14, height: STAGE_H }} onClick={(e) => {
          const i = Math.floor(((e.clientY - e.currentTarget.getBoundingClientRect().top) / STAGE_H) * n);
          const r = rows[Math.max(0, Math.min(n - 1, i))];
          onPick(r.key);
          show(r.key);
        }} />}
        {n ? items : empty && <div className="fan-empty" style={{ left: listX }}>{empty}</div>}
      </>}
    </section>
  );
}
