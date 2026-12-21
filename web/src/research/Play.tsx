import { type ReactNode, useEffect, useLayoutEffect, useRef, useState } from "react";
import { clock } from "../live";
import { Markdown, plain } from "../ui";
import { readable, tidy, type Step } from "./model";

const still = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;
const PLAY_S = 24; // a whole run replays in about this long

/** Where in the run we are: at its end (or following it live) until you move the slider or press play. */
export function usePlayhead(end: number) {
  const [at, setAt] = useState<number | null>(null);
  const [playing, setPlaying] = useState(false);
  const pos = useRef(0);
  useEffect(() => {
    if (!playing) return;
    let last = performance.now();
    const id = setInterval(() => {
      const now = performance.now();
      pos.current += ((now - last) / 1000) * Math.max(1, end / PLAY_S);
      last = now;
      if (pos.current >= end) { setPlaying(false); setAt(null); } else setAt(pos.current);
    }, still() ? 1000 : 66);
    return () => clearInterval(id);
  }, [playing, end]);
  return {
    t: at ?? end, end, atEnd: at === null, playing,
    move: (s: number) => { setPlaying(false); pos.current = s; setAt(s >= end - 0.5 ? null : s); },
    toggle: () => { if (!playing && at === null) { pos.current = 0; setAt(0); } setPlaying(!playing); },
    toEnd: () => { setPlaying(false); setAt(null); },
  };
}
export type Playhead = ReturnType<typeof usePlayhead>;

export function ReplayBar({ head, live, marks, label }: {
  head: Playhead; live: boolean; marks: { key: number; t: number; h: number; color: string }[]; label: string;
}) {
  const { t, end, atEnd, playing, move, toggle, toEnd } = head;
  return (
    <section className="replay" aria-label="Replay">
      <button type="button" onClick={toggle}>{playing ? "Pause" : atEnd ? "Replay" : "Play"}</button>
      <div className="scrub">
        <svg aria-hidden="true" width="100%" height="44" preserveAspectRatio="none" viewBox="0 0 1000 44">
          <path d="M0 43 H1000" className="base" />
          {marks.map((m) => <path key={m.key} d={`M${((Math.min(m.t, end) / end) * 998 + 1).toFixed(1)} 43 v${-m.h}`} className={m.t <= t ? "" : "ahead"} style={{ color: m.color }} />)}
        </svg>
        <input type="range" min={0} max={end} step="any" value={t} onChange={(e) => move(Number(e.target.value))}
          onKeyDown={(e) => {
            const by = { ArrowLeft: -end / 60, ArrowDown: -end / 60, ArrowRight: end / 60, ArrowUp: end / 60 }[e.key];
            if (by) { e.preventDefault(); move(Math.max(0, Math.min(end, t + by))); }
          }}
          aria-label={label} aria-valuetext={`${clock(t)} of ${clock(end)}`} />
      </div>
      {live && !atEnd ? <button type="button" className="to-live" onClick={toEnd}><span className="live-dot sm" aria-hidden="true" />Back to live</button>
        : <span className="mono clock">{clock(t)}</span>}
    </section>
  );
}

export const wordsOf = (steps: Step[]) => steps.filter((s) => (s.kind === "note" && !/^\W*plan\s*:[^\n]*$/i.test(s.text.trim())) || (s.kind === "done" && s.text.length > 30));

/** Steps on the left, what the agents wrote on the right. ``steps`` newest first. */
export function Activity({ steps, title, action, wordsTitle, words, color, before }: {
  steps: Step[]; title: string; action?: ReactNode; wordsTitle: string; words: Step[]; color: ((id: string) => string) | null; before?: ReactNode;
}) {
  return (
    <div className="r-activity">
      <section aria-labelledby="r-feed-h">
        <header><h2 id="r-feed-h">{title}</h2>{action}</header>
        <Feed steps={steps} color={color} />
      </section>
      <section aria-labelledby="r-words-h">
        <h2 id="r-words-h">{wordsTitle}</h2>
        <div className="r-words" tabIndex={0} role="group" aria-labelledby="r-words-h">
          {before}
          {words.map((s) => <Word key={s.seq} s={s} color={color?.(s.agent)} />)}
          {!words.length && !before && <p className="muted">Nothing written yet. It is still searching and reading.</p>}
        </div>
      </section>
    </div>
  );
}

const WORD_MAX = 230; // px of a message shown before "Read on"

/** One agent message, as the markdown it was written in (tables, lists, bold). A long one is cut by height and
 * fades out, so a table or list is never cut mid-row. */
function Word({ s, color }: { s: Step; color?: string }) {
  const [open, setOpen] = useState(false);
  const [long, setLong] = useState(false);
  const body = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => { setLong((body.current?.scrollHeight ?? 0) > WORD_MAX + 40); }, [s.text]);
  return (
    <div className="word"><p className="kicker"><b style={{ color }}>{s.who}</b> at {clock(s.t)}</p>
      <div ref={body} className={`word-body${long && !open ? " clamped" : ""}`} style={long && !open ? { maxHeight: WORD_MAX } : undefined}>
        <Markdown text={tidy(s.text)} /></div>
      {long && <button type="button" className="ghost small" aria-expanded={open} onClick={() => setOpen(!open)}>{open ? "Show less" : "Read on"}</button>}</div>
  );
}

function Feed({ steps, color }: { steps: Step[]; color: ((id: string) => string) | null }) {
  const [shown, setShown] = useState(60);
  return (
    <ol className={`r-feed${color ? " named" : ""}`} tabIndex={0} aria-labelledby="r-feed-h">
      {steps.slice(0, shown).map((s) => (
        <li key={s.seq}>
          <span className="mono">{clock(s.t)}</span>
          {color && <b className="by" style={{ color: color(s.agent) }} title={s.who}>{s.who}</b>}
          <span className="what"><b className={s.error ? "bad-text" : ""}>{s.kind === "read" ? (s.error ? "Could not open" : "Opened") : s.kind === "verdict" ? `${s.verb}:` : s.verb}</b>{" "}
            {s.url ? <a href={s.url} target="_blank" rel="noreferrer">{s.title || s.text}</a> : s.kind === "note" ? firstLine(s.text) : plain(s.text)}
            {s.detail && <small>{s.detail.replace(/^Asked:/, "Looking for:")}</small>}
            {s.error && <small className="bad-text">{s.error}</small>}</span>
        </li>))}
      {steps.length > shown && <li className="more"><button type="button" className="ghost small" onClick={() => setShown(shown + 200)}>Show {Math.min(200, steps.length - shown)} earlier steps</button></li>}
    </ol>
  );
}
const firstLine = (s: string) => { const x = readable(s).split("\n")[0]; return x.length > 180 ? `${x.slice(0, 180).replace(/\s+\S*$/, "")}…` : x; };
