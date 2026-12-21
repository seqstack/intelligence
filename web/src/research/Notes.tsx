import { useEffect, useRef, useState } from "react";
import { api, type Row } from "../api";
import { go } from "../App";
import { clock } from "../live";
import { useAction } from "../ui";
import { count, type RunNote } from "./model";
import type { NoteBeam } from "./Prism";

const TAKES = ["draft", "queued", "running", "paused"];
const drafts = new Map<string, string>(); // what you were writing survives a look at another view

/** Notes to a run. The question is the light going into the prism, and every note is a beam of its own: a stub at the
    edge until you write, longer with every word, through the glass once the agent has read it. */
export function useNotes({ job, notes, t, atEnd, live, reload, onWriting }: {
  job: Row; notes: RunNote[]; t: number; atEnd: boolean; live: boolean; reload: () => void; onWriting: (on: boolean) => void;
}) {
  const [text, setText] = useState(() => drafts.get(job.id) ?? "");
  const [writing, setWriting] = useState(!!text);
  const [near, setNear] = useState(false);
  const [sent, setSent] = useState<RunNote[]>([]); // until the story has them
  const research = ["research", "maintenance"].includes(job.kind), takes = research && TAKES.includes(job.status);
  useEffect(() => { if (text) drafts.set(job.id, text); else drafts.delete(job.id); }, [job.id, text]);
  useEffect(() => { onWriting(writing); return () => onWriting(false); }, [writing, onWriting]);

  const all = [...notes, ...sent.filter((s) => !notes.some((n) => n.id === s.id))];
  const shown = (atEnd ? all : all.filter((n) => n.t <= t)).map((n) =>
    n.read_t !== null && n.read_t > t && !atEnd ? { ...n, status: "waiting" as const, reply: null } : n);
  const open = takes && atEnd;
  const beams: NoteBeam[] = shown.map((n) => ({ reach: n.status === "read" ? 1 : n.status === "missed" ? 0.62 : 0.9, moving: live && n.status === "waiting" }));
  if (writing) beams.push({ reach: text.trim() ? 0.22 + 0.66 * (1 - Math.exp(-text.trim().length / 55)) : 0.16 });
  else if (open) beams.push({ reach: near ? 0.3 : 0.1 });
  // The glass lights up once when a note gets there while you watch.
  const fresh = live ? [...shown].reverse().find((n) => n.read_t !== null && !n.with_request && t - n.read_t < 8) : undefined;
  return {
    any: open || writing || shown.length > 0, shown, beams, flash: fresh?.id ?? null, open, takes, writing, text, setText, setNear,
    start: () => { setNear(false); setWriting(true); },
    stop: () => { setText(""); setWriting(false); },
    add: (n: RunNote) => { setSent((s) => [...s, n]); setText(""); setWriting(false); reload(); },
  };
}
export type NotesState = ReturnType<typeof useNotes>;

export function Notes({ job, state, who, several }: { job: Row; state: NotesState; who: string; several: boolean }) {
  const { shown, writing, open } = state;
  const [every, setEvery] = useState(false);
  const opener = useRef<HTMLButtonElement>(null), was = useRef(writing), back = useRef(false);
  // Focus goes back to the button, without drawing the next beam out: that is for when you go there yourself.
  useEffect(() => { if (was.current && !writing) { back.current = true; opener.current?.focus({ preventScroll: true }); back.current = false; } was.current = writing; }, [writing]);
  const last = shown[shown.length - 1], earlier = shown.slice(0, -1);
  return (
    <section className="r-notes" aria-label="Your notes to this run">
      {every && earlier.length > 0 && <ol className="n-earlier">{earlier.map((n) => <li key={n.id}><Note n={n} job={job} who={who} /></li>)}</ol>}
      {last && (!writing || every) && <Note n={last} job={job} who={who} big />}
      {writing ? <Writer job={job} state={state} who={who} several={several} /> : (open || earlier.length > 0) && <p className="n-acts">
        {open && <button ref={opener} type="button" className="n-add" onPointerEnter={() => state.setNear(true)} onPointerLeave={() => state.setNear(false)}
          onFocus={() => state.setNear(!back.current)} onBlur={() => state.setNear(false)} onClick={state.start}>{last ? "Add another note" : "Add a note"}</button>}
        {earlier.length > 0 && <button type="button" className="n-more" aria-expanded={every} onClick={() => setEvery(!every)}>{every ? "Only the last note" : count(earlier.length, "earlier note")}</button>}
      </p>}
    </section>
  );
}

function Note({ n, job, who, big }: { n: RunNote; job: Row; who: string; big?: boolean }) {
  const { run, busy } = useAction();
  const state = n.status === "read" ? (n.with_request ? "Went in with the question" : `The ${who} read it at ${clock(n.read_t!)}`)
    : n.status === "missed" ? `The ${who} did not get to this`
      : job.status === "queued" && !job.started_at ? "Goes in with the question" : ["paused", "queued"].includes(job.status) ? "Goes in when the run carries on" : `On its way to the ${who}`;
  return (
    <div className={`n-note${big ? " big" : ""}`}>
      <p className="kicker" role={big ? "status" : undefined}>{state}</p>
      <p className="n-text">{n.text}</p>
      {n.reply && <p className="n-reply">{n.reply.replace(/^./, (c) => c.toUpperCase())}</p>}
      {n.status === "missed" && ["verifying", "review_ready", "published"].includes(job.status) && <button type="button" className="small" disabled={busy}
        onClick={() => followUp(run, job, n.text)}>Start a follow-up with it</button>}
    </div>
  );
}

const followUp = (run: ReturnType<typeof useAction>["run"], job: Row, text: string) =>
  run(() => api.post(`/jobs/${job.id}/follow-up`, { prompt: text }), "Follow-up queued").then((r) => { if (r) { drafts.delete(job.id); go({ section: "studio", id: r.id }); } });

function Writer({ job, state, who, several }: { job: Row; state: NotesState; who: string; several: boolean }) {
  const { text, setText, takes } = state;
  const { run, busy } = useAction();
  const box = useRef<HTMLTextAreaElement>(null);
  const ready = text.trim().length > 1 && !busy, ended = !takes;
  useEffect(() => { box.current?.focus({ preventScroll: true }); }, []);
  useEffect(() => { const el = box.current; if (el) { el.style.height = "auto"; el.style.height = `${el.scrollHeight}px`; } }, [text]);
  const send = async () => {
    if (!ready) return;
    if (ended) { await followUp(run, job, text.trim()); return; }
    const n = await run(() => api.post(`/jobs/${job.id}/notes`, { text: text.trim() }));
    if (n) state.add({ id: n.id, text: n.text, t: Number.MAX_SAFE_INTEGER, read_t: null, with_request: false, status: "waiting", reply: null });
  };
  return (
    <form className="n-write" onSubmit={(e) => { e.preventDefault(); send(); }}>
      <label className="kicker" htmlFor="n-text">{job.status === "queued" ? "A note to go in with the question" : `A note to the ${who}`}</label>
      <textarea id="n-text" ref={box} rows={1} maxLength={2000} value={text} readOnly={busy} aria-describedby="n-how" placeholder="Also look at…"
        onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Escape") { e.preventDefault(); state.stop(); }
          if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); send(); }
        }} />
      <div className="n-acts">
        <button className="primary" disabled={!ready}>{ended ? "Start a follow-up" : "Send"}</button>
        <button type="button" className="ghost" onClick={state.stop}>Cancel</button>
      </div>
      <p id="n-how" className="n-how">{ended ? "The run has ended. A follow-up starts from its report." : job.status === "queued" ? "Read before the first step."
        : `Read at its next step.${several ? " The helpers carry on." : ""}`}</p>
    </form>
  );
}
