// Figures in lesson answers (plans/learning-plans.md): Claude writes them as fenced blocks in its markdown, and the page
// draws them. ```plot is JSON the page plots itself, so curves are exact; ```diagram is Mermaid, laid out by the page;
// ```svg is a sketch, stripped to plain shapes and labels. Each takes the page's colours, in light and dark.
import { useEffect, useMemo, useState } from "react";
import DOMPurify from "dompurify";
import { marked } from "marked";
import { compile } from "./formula";

// --------------------------------------------------------------------------- splitting an answer

export type Kind = "plot" | "diagram" | "svg";
export type FigurePiece = { kind: "figure"; type: Kind; src: string; caption: string; open?: boolean; cut?: boolean };
export type Piece = { kind: "text"; md: string } | FigurePiece;

const FENCE = /```(plot|diagram|mermaid|svg)[^\n]*\n([\s\S]*?)\n?```[ \t]*(?:\n|$)/g;
const CAPTION = /^\s*(?:[*_]{1,2})?Figure:(?:[*_]{1,2})?\s*(.+?)\s*(?:[*_]{1,2})?[ \t]*(?:\n|$)/;
const OPEN = /```(plot|diagram|mermaid|svg)[^\n]*(?:\n(?:(?!```)[\s\S])*)?$/;
const kindOf = (t: string): Kind => (t === "mermaid" ? "diagram" : t) as Kind;

/** An answer's markdown as text and figures. A "Figure: …" line right after a figure is its caption. While the answer
 *  is still being written, a figure that has begun but not ended is returned as open (drawn once it's complete). */
export function pieces(md: string, streaming = false): Piece[] {
  const out: Piece[] = [];
  let at = 0;
  for (const m of md.matchAll(FENCE)) {
    if (m.index! < at) continue;
    if (m.index! > at) out.push({ kind: "text", md: md.slice(at, m.index) });
    at = m.index! + m[0].length;
    const cap = CAPTION.exec(md.slice(at));
    if (cap) at += cap[0].length;
    out.push({ kind: "figure", type: kindOf(m[1]), src: m[2].trim(), caption: cap?.[1] ?? "" });
  }
  let tail = md.slice(at);
  // A figure that has begun but not ended: still being written, or, in a finished answer, cut off (the answer was
  // cut there too).
  const open = OPEN.exec(tail);
  if (open) {
    out.push({ kind: "text", md: tail.slice(0, open.index) });
    out.push({ kind: "figure", type: kindOf(open[1]), src: "", caption: "", ...(streaming ? { open: true } : { cut: true }) });
    return out.filter((p) => p.kind === "figure" || p.md.trim());
  }
  if (streaming) tail = tail.replace(/`{1,3}[a-z]*$/, ""); // a fence still being typed
  out.push({ kind: "text", md: tail });
  return out.filter((p) => p.kind === "figure" || p.md.trim());
}

/** Markdown that may hold figures. ``html`` turns a text part into HTML (sanitised, with the page's markers). */
export function FigureMarkdown({ md, html, inline = plainInline, streaming = false, className = "" }:
  { md: string; html: (md: string) => string; inline?: (md: string) => string; streaming?: boolean; className?: string }) {
  const ps = useMemo(() => pieces(md, streaming), [md, streaming]);
  return (
    <div className={`fig-md ${className}${streaming ? " streaming" : ""}`}>
      {ps.map((p, i) => p.kind === "text"
        ? <div key={i} className="md md-part" dangerouslySetInnerHTML={{ __html: html(p.md) }} />
        : <Figure key={i} p={p} inline={inline} />)}
    </div>
  );
}

const LABEL: Record<Kind, [string, string]> = {
  plot: ["Plot", "drawn from the formula"], diagram: ["Diagram", ""], svg: ["Sketch", "illustration, not to scale"],
};

const plainInline = (md: string) => DOMPurify.sanitize(marked.parseInline(md, { async: false }) as string);

/** ``inline`` turns the caption's markdown into HTML (lessons typeset formulas in it too). */
export function Figure({ p, inline = plainInline }: { p: FigurePiece; inline?: (md: string) => string }) {
  const [label, note] = LABEL[p.type];
  const caption = useMemo(() => inline(p.caption.charAt(0).toUpperCase() + p.caption.slice(1)), [p.caption, inline]);
  return (
    <figure className={`fig fig-${p.type}`}>
      {p.open ? <div className="fig-drawing"><span className="pulse" />Drawing a {label.toLowerCase()}…</div>
        : p.cut ? <div className="fig-broken"><span className="muted small">This {label.toLowerCase()} was cut off before it was finished, and the answer with it. Press “Draw it” to try again.</span></div>
        : p.type === "plot" ? <Plot src={p.src} /> : p.type === "diagram" ? <Diagram src={p.src} /> : <Sketch src={p.src} />}
      {!p.open && !p.cut && <figcaption><b>{label}{caption ? "." : ""}</b> <span dangerouslySetInnerHTML={{ __html: caption }} />
        {note && <span className="muted"> ({note})</span>}</figcaption>}
    </figure>
  );
}

function Broken({ what, src }: { what: string; src: string }) {
  return (
    <div className="fig-broken">
      <span className="muted small">This {what} couldn't be drawn.</span>
      <details><summary className="small">What Claude wrote</summary><pre>{src}</pre></details>
    </div>
  );
}

// --------------------------------------------------------------------------- plot

type Spec = {
  x: [number, number]; y?: [number, number]; xticks?: string;
  curves?: { f: string; label?: string; dashed?: boolean }[];
  points?: { x: number; y: number; label?: string }[];
  segments?: { from: [number, number]; to: [number, number]; label?: string }[];
  areas?: { f: string; from: number; to: number }[];
};

const W = 560, H = 300, M = { l: 44, r: 18, t: 14, b: 30 };

function niceTicks(lo: number, hi: number, n = 6): number[] {
  const raw = (hi - lo) / n, mag = Math.pow(10, Math.floor(Math.log10(raw)));
  const step = [1, 2, 2.5, 5, 10].map((k) => k * mag).find((k) => k >= raw) ?? mag * 10;
  const out = [];
  for (let v = Math.ceil(lo / step) * step; v <= hi + step * 1e-9; v += step) out.push(Math.abs(v) < step * 1e-9 ? 0 : v);
  return out;
}
const num = (v: number) => String(Number(v.toFixed(4))).replace("-", "−");
function piLabel(k: number): string { // k halves of π
  if (k === 0) return "0";
  const sign = k < 0 ? "−" : "", a = Math.abs(k);
  return sign + (a % 2 === 0 ? `${a / 2 === 1 ? "" : a / 2}π` : `${a === 1 ? "" : a}π/2`);
}

function Plot({ src }: { src: string }) {
  const out = useMemo(() => {
    try { return { svg: drawPlot(JSON.parse(src) as Spec) }; } catch (e) { return { error: String(e) }; }
  }, [src]);
  if ("error" in out) return <Broken what="plot" src={src} />;
  return out.svg;
}

function drawPlot(spec: Spec) {
  const [x0, x1] = spec.x ?? [];
  if (!(Number.isFinite(x0) && Number.isFinite(x1) && x1 > x0)) throw new Error("x range");
  const curves = (spec.curves ?? []).slice(0, 4).map((c) => ({ ...c, fn: compile(c.f) }));
  const areas = (spec.areas ?? []).slice(0, 3).map((a) => ({ ...a, fn: compile(a.f) }));
  const N = 400, xs = Array.from({ length: N + 1 }, (_, k) => x0 + ((x1 - x0) * k) / N);
  const ys = curves.map((c) => xs.map((x) => c.fn(x)));
  let [lo, hi] = spec.y ?? [NaN, NaN];
  if (!(Number.isFinite(lo) && Number.isFinite(hi) && hi > lo)) {
    const all = [...ys.flat(), ...(spec.points ?? []).map((p) => p.y), ...(spec.segments ?? []).flatMap((s) => [s.from[1], s.to[1]])]
      .filter(Number.isFinite).sort((a, b) => a - b);
    if (!all.length) { lo = -1; hi = 1; } else {
      lo = all[Math.floor(all.length * 0.02)]; hi = all[Math.ceil(all.length * 0.98) - 1];
      if (hi - lo < 1e-9) { lo -= 1; hi += 1; }
      const span = hi - lo;
      if (lo > 0 && lo < span * 0.35) lo = 0;
      if (hi < 0 && -hi < span * 0.35) hi = 0;
      lo -= span * 0.08; hi += span * 0.08;
    }
  }
  const span = hi - lo;
  const sx = (x: number) => M.l + ((x - x0) / (x1 - x0)) * (W - M.l - M.r);
  const sy = (y: number) => M.t + ((hi - y) / span) * (H - M.t - M.b);
  const path = (vals: number[]) => {
    let d = "", pen = false;
    vals.forEach((y, k) => {
      const ok = Number.isFinite(y) && y > lo - span * 3 && y < hi + span * 3 && !(k && Math.abs(y - vals[k - 1]) > span * 1.5);
      if (!ok) { pen = false; return; }
      d += `${pen ? "L" : "M"}${sx(xs[k]).toFixed(1)},${sy(y).toFixed(1)}`;
      pen = true;
    });
    return d;
  };
  const xt: [number, string][] = spec.xticks === "pi"
    ? Array.from({ length: Math.floor(x1 / (Math.PI / 2)) - Math.ceil(x0 / (Math.PI / 2)) + 1 },
        (_, k) => Math.ceil(x0 / (Math.PI / 2)) + k).map((k) => [(k * Math.PI) / 2, piLabel(k)])
    : niceTicks(x0, x1).map((v) => [v, num(v)]);
  const yt = niceTicks(lo, hi, 5);
  const ax = lo <= 0 && hi >= 0 ? sy(0) : H - M.b, ay = x0 <= 0 && x1 >= 0 ? sx(0) : M.l;
  const id = `clip${Math.random().toString(36).slice(2, 8)}`;
  // A label sits up and to the right of its point, or to the left and below where that would leave the plot.
  const near = (x: number, y: number, gap: number) => ({
    x: x > W - M.r - 90 ? x - gap : x + gap, y: y < M.t + 16 ? y + gap + 10 : y - gap,
    textAnchor: (x > W - M.r - 90 ? "end" : "start") as "end" | "start",
  });
  const labelled = curves.filter((c) => c.label);
  return (
    <>
      <svg className="plot" viewBox={`0 0 ${W} ${H}`} role="img"
        aria-label={`Plot of ${curves.map((c) => c.label || c.f).join(", ") || "points"} for x from ${num(x0)} to ${num(x1)}`}>
        <defs><clipPath id={id}><rect x={M.l} y={M.t} width={W - M.l - M.r} height={H - M.t - M.b} /></clipPath></defs>
        {xt.map(([v]) => <line key={`gx${v}`} className="grid" x1={sx(v)} x2={sx(v)} y1={M.t} y2={H - M.b} />)}
        {yt.map((v) => <line key={`gy${v}`} className="grid" x1={M.l} x2={W - M.r} y1={sy(v)} y2={sy(v)} />)}
        <line className="axis" x1={M.l} x2={W - M.r} y1={ax} y2={ax} />
        <line className="axis" x1={ay} x2={ay} y1={M.t} y2={H - M.b} />
        {xt.map(([v, l]) => <text key={`tx${v}`} className="tick" x={sx(v)} y={H - M.b + 18} textAnchor="middle">{l}</text>)}
        {yt.map((v) => <text key={`ty${v}`} className="tick" x={M.l - 8} y={sy(v) + 4} textAnchor="end">{num(v)}</text>)}
        <g clipPath={`url(#${id})`}>
          {areas.map((a, k) => {
            const n = 120, pts = Array.from({ length: n + 1 }, (_, j) => a.from + ((a.to - a.from) * j) / n)
              .map((x) => [x, a.fn(x)]).filter(([, y]) => Number.isFinite(y));
            if (!pts.length) return null;
            const d = `M${sx(a.from)},${sy(0)}` + pts.map(([x, y]) => `L${sx(x).toFixed(1)},${sy(y).toFixed(1)}`).join("") + `L${sx(a.to)},${sy(0)}Z`;
            return <path key={`a${k}`} className="area" d={d} />;
          })}
          {curves.map((c, k) => <path key={`c${k}`} className={`curve c${k}${c.dashed ? " dashed" : ""}`} d={path(ys[k])} />)}
          {(spec.segments ?? []).slice(0, 6).map((s, k) => <line key={`s${k}`} className="segment"
            x1={sx(s.from[0])} y1={sy(s.from[1])} x2={sx(s.to[0])} y2={sy(s.to[1])} />)}
        </g>
        {(spec.segments ?? []).slice(0, 6).map((s, k) => s.label &&
          <text key={`sl${k}`} className="label" {...near(sx(s.to[0]), sy(s.to[1]), 6)}>{s.label}</text>)}
        {(spec.points ?? []).slice(0, 12).map((p, k) => (
          <g key={`p${k}`}><circle className="point" cx={sx(p.x)} cy={sy(p.y)} r={4} />
            {p.label && <text className="label" {...near(sx(p.x), sy(p.y), 7)}>{p.label}</text>}</g>))}
      </svg>
      {labelled.length > 0 && (
        <div className="plot-legend">{curves.map((c, k) => c.label &&
          <span key={k}><i className={`swatch c${k}${c.dashed ? " dashed" : ""}`} />{c.label}</span>)}</div>)}
    </>
  );
}

// --------------------------------------------------------------------------- diagram

let mermaid: Promise<typeof import("mermaid").default> | null = null;
let seq = 0;

/** Whether the page is dark, following the theme switch. */
function useDark(): boolean {
  const [dark, setDark] = useState(document.documentElement.dataset.theme === "dark");
  useEffect(() => {
    const o = new MutationObserver(() => setDark(document.documentElement.dataset.theme === "dark"));
    o.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    return () => o.disconnect();
  }, []);
  return dark;
}

function Diagram({ src }: { src: string }) {
  const dark = useDark();
  const [svg, setSvg] = useState<string | null>(null);
  const [broken, setBroken] = useState(false);
  useEffect(() => {
    let live = true;
    (async () => {
      mermaid ??= import("mermaid").then((m) => m.default);
      const m = await mermaid;
      const v = (n: string) => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
      m.initialize({
        startOnLoad: false, securityLevel: "strict", theme: "base", fontFamily: "Geist, system-ui, sans-serif",
        themeVariables: {
          darkMode: dark, background: v("--panel"), fontSize: "14px",
          primaryColor: v("--panel"), primaryTextColor: v("--text"), primaryBorderColor: v("--faint"),
          secondaryColor: v("--accent-soft"), secondaryTextColor: v("--text"), secondaryBorderColor: v("--accent-line"),
          tertiaryColor: v("--panel2"), tertiaryTextColor: v("--text"), tertiaryBorderColor: v("--line"),
          lineColor: v("--muted"), textColor: v("--text"), edgeLabelBackground: v("--panel"),
          clusterBkg: v("--panel2"), clusterBorder: v("--line"), noteBkgColor: v("--accent-soft"), noteTextColor: v("--text"),
        },
      });
      await m.parse(src);
      const out = await m.render(`fig-diagram-${++seq}`, src);
      if (live) { setSvg(out.svg); setBroken(false); }
    })().catch(() => { if (live) setBroken(true); });
    return () => { live = false; };
  }, [src, dark]);
  if (broken) return <Broken what="diagram" src={src} />;
  if (!svg) return <div className="fig-drawing"><span className="pulse" />Laying out the diagram…</div>;
  return <div className="diagram" dangerouslySetInnerHTML={{ __html: svg }} />;
}

// --------------------------------------------------------------------------- sketch

const SKETCH = {
  USE_PROFILES: { svg: true },
  FORBID_TAGS: ["style", "image", "use", "foreignObject", "a", "script", "animate", "set", "animateMotion",
    "animateTransform", "filter", "mask", "pattern", "symbol", "marker"],
  FORBID_ATTR: ["style", "href", "xlink:href"],
  RETURN_DOM_FRAGMENT: true,
};

/** Claude's SVG reduced to plain shapes and labels: no scripts, links, images or styles, and no colours other than
 *  "none" and currentColor, so the page's colours (and classes accent, soft, muted) decide how it looks. */
export function cleanSketch(src: string): string | null {
  const frag = DOMPurify.sanitize(src, SKETCH) as unknown as DocumentFragment;
  const svg = frag.querySelector("svg");
  if (!svg || !svg.getAttribute("viewBox")) return null;
  for (const el of [svg, ...svg.querySelectorAll("*")]) {
    for (const a of ["fill", "stroke", "color", "stop-color"]) {
      const val = el.getAttribute(a);
      if (val && !/^(none|currentColor|transparent)$/i.test(val)) el.removeAttribute(a);
    }
    const cls = (el.getAttribute("class") ?? "").split(/\s+/).filter((c) => ["accent", "soft", "muted"].includes(c));
    if (cls.length) el.setAttribute("class", cls.join(" ")); else el.removeAttribute("class");
  }
  svg.removeAttribute("width"); // the figure's width decides its size
  svg.removeAttribute("height");
  svg.setAttribute("role", "img");
  const box = document.createElement("div");
  box.appendChild(svg);
  return box.innerHTML;
}

function Sketch({ src }: { src: string }) {
  const html = useMemo(() => cleanSketch(src), [src]);
  if (!html) return <Broken what="sketch" src={src} />;
  return <div className="sketch" dangerouslySetInnerHTML={{ __html: html }} />;
}
