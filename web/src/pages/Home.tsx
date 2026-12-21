import { useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { api, type Row } from "../api";
import { ASK_EVENT, type PageProps } from "../App";
import { Badge, DecisionRow, Empty, useAction, useAutoGrow, useLoad, usePoll, When } from "../ui";
import { bannerUrl } from "../wiki/outline";
import { startAsk } from "./Ask";
import { GapResearch } from "./Wiki";
import { useLive } from "../live";

export default function Home({ ws }: PageProps) {
  const home = useLoad(() => api.get("/home"), []);
  usePoll(home.reload, 60000);
  const d = home.data;
  const t: Row | undefined = d?.today;
  const now = new Date();
  const day = now.toLocaleDateString(undefined, { weekday: "long", day: "numeric", month: "long" });
  const hour = now.getHours();
  const hello = hour < 5 ? "Good evening" : hour < 12 ? "Good morning" : hour < 18 ? "Good afternoon" : "Good evening";
  const grew = d?.week?.claims > 0;
  return (
    <div className="page home today">
      <Ask ws={ws}
        title={grew ? `${hello}. You know a little more than last week.` : `${hello}.`}
        lead={<span className="muted">{day}</span>}
        summary={d && grew && <p className="today-summary">Your encyclopedia gained <b>{d.week.claims.toLocaleString()} verified
          {d.week.claims === 1 ? " fact" : " facts"}</b> this week{t && t.growth.subjects.length > 1 ? ` across ${t.growth.subjects.length} areas` : ""}.
          {d.held_back > 0 && <> <b>{d.held_back} {d.held_back === 1 ? "finding was" : "findings were"}</b> kept out because
            their sources didn't back them up.</>}</p>} />
      {!d ? <Empty>{home.error ?? "Loading…"}</Empty> : <>
        {d.decisions?.length > 0 && <Decisions items={d.decisions} ws={ws.id} />}
        <AtWork ws={ws.id} />
        {!t ? <p className="muted">Restart the app to see the fact of the day, your learning plan and the week's growth here.</p> : <>
          <div className="today-row">
            {t.fact && <Fact first={t.fact} ws={ws.id} />}
            <KeepLearning t={t} recall={d.recall ?? []} ws={ws.id} />
          </div>
          {t.fresh.pages.length > 0 && <Fresh fresh={t.fresh} />}
          <div className="today-row">
            <Growth ws={ws.id} growth={t.growth} />
            {t.gaps.length > 0 && <NextGaps gaps={t.gaps} reload={home.reload} />}
          </div>
          <BehindTheScenes week={d.week} skill={d.skill} scheduled={t.scheduled} ws={ws.id} />
        </>}
      </>}
    </div>
  );
}

// --------------------------------------------------------------------------- fact of the day

/** One verified claim, word for word, with the figure it turns on shown large. "Another fact" steps through the
 *  day's list; "Quiz me on it later" saves it for spaced review with the figure as the answer. */
function Fact({ first, ws }: { first: Row; ws: string }) {
  const [offset, setOffset] = useState(0);
  const [f, setF] = useState<Row>(first);
  const [saved, setSaved] = useState<Record<string, boolean>>({});
  const { run, busy } = useAction();
  useEffect(() => { if (offset === 0) setF(first); }, [first, offset]);
  const another = async () => {
    const next = offset + 1;
    const r = await run(() => api.get<Row>(`/today/fact?offset=${next}`));
    if (r) { setOffset(next); setF(r); }
  };
  const isSaved = f.saved || saved[f.claim_id];
  const save = async () => {
    const r = await run(() => api.post<Row>("/today/fact/save", { claim_id: f.claim_id, topic_id: f.topic_id }),
      (x) => `Saved. It comes back for review in ${x.due_in_days} days.`);
    if (r) setSaved({ ...saved, [f.claim_id]: true });
  };
  return (
    <section className="card today-fact" aria-label="Fact of the day">
      {f.art_id ? <img className="today-fact-art" src={`/api/fact-art/${f.art_id}`} alt={f.art_alt} />
        : f.banner_id && <img className="today-fact-art" src={bannerUrl(f.banner_id)} alt="" />}
      <div className="today-fact-body">
        <div className="today-kicker"><span>Fact of the day</span><span className="muted">{f.n} of {f.of}</span></div>
        <p className="today-figure">{f.figure}</p>
        <p className="today-fact-text">{f.text}</p>
        <p className="muted small">Verified claim · <a href={`#/${f.workspace_id}/wiki/${f.topic_id}`}>{f.page}</a> · {f.subject}
          {f.sources > 0 && <> · <span className="good-text">{f.sources} {f.sources === 1 ? "source backs" : "sources back"} it</span></>}</p>
        <div className="row wrap today-actions">
          <a className="button primary" href={`#/${f.workspace_id}/wiki/${f.topic_id}`}>Read the page</a>
          <button disabled={busy} onClick={another}>Another fact</button>
          <button disabled={busy || isSaved} onClick={save}>{isSaved ? "Saved for review" : "Quiz me on it later"}</button>
        </div>
      </div>
    </section>
  );
}

// --------------------------------------------------------------------------- learning

function KeepLearning({ t, recall, ws }: { t: Row; recall: Row[]; ws: string }) {
  const p = t.plan;
  const due = recall.reduce((n: number, r: Row) => n + r.due, 0);
  return (
    <section className="card today-learn" aria-label="Keep learning">
      <h2>Keep learning</h2>
      {p ? (
        <div className="today-plan">
          <span className="muted small">Learning plan</span>
          <a className="today-plan-title" href={`#/${p.workspace_id ?? ws}/project/${p.id}`}>{p.title}</a>
          <ol className="today-stages" aria-label="Stages">
            {p.stages.map((s: Row) => (
              <li key={s.position} className={s.state} title={`${s.title} · ${s.state === "done" ? "done" : s.state === "now" ? "now" : "later"}`}>
                <span className="sr-only">{s.title}: {s.state}</span></li>))}
          </ol>
          <span className="muted small">Stage {p.current.position} of {p.stages.length - 1} · {p.current.title}
            {p.done > 0 && ` · ${p.done} done`}</span>
          <a className="button primary small today-cta" href={`#/${p.workspace_id ?? ws}/project/${p.id}`}>Continue: {p.current.title}</a>
        </div>
      ) : <p className="muted">No learning plan in hand. Ask Claude to make one for something you want to learn.</p>}
      <dl className="today-stats">
        <div><dt>Pages learned</dt><dd>{t.learned.count}</dd></div>
        <div><dt>Review questions due</dt><dd>{due > 0
          ? <a href={`#/${recall[0].workspace_id}/wiki/review`}>{due} · review now</a>
          : <span className="good-text">None today</span>}</dd></div>
      </dl>
      {t.learned.recent.length > 0 && <p className="muted small">Last learned: {t.learned.recent.map((r: Row, i: number) => (
        <span key={r.id}>{i > 0 && ", "}<a href={`#/${r.workspace_id}/wiki/${r.id}`}>{r.title}</a></span>))}</p>}
    </section>
  );
}

// --------------------------------------------------------------------------- the encyclopedia

function Fresh({ fresh }: { fresh: Row }) {
  const more = fresh.total - fresh.pages.length;
  return (
    <section className="today-fresh" aria-label="Fresh in your encyclopedia">
      <div className="today-head">
        <h2>Fresh in your encyclopedia</h2>
        <span className="muted">Written in the last two days{more > 0 && ` · ${more} more`}{fresh.writing > 0 && ` · ${fresh.writing} being written`}</span>
      </div>
      <div className="today-fresh-grid">
        {fresh.pages.map((p: Row) => (
          <a key={p.id} className="today-page" href={`#/${p.workspace_id}/wiki/${p.id}`}>
            {p.banner_id ? <img src={bannerUrl(p.banner_id)} alt="" /> : <span className="today-page-blank" aria-hidden="true">{p.title.slice(0, 1)}</span>}
            <span className="today-page-text"><span className="muted small">{p.kind}</span><b>{p.title}</b></span>
          </a>))}
      </div>
    </section>
  );
}

function Growth({ ws, growth }: { ws: string; growth: Row }) {
  const max = Math.max(1, ...growth.days.map((d: Row) => d.n));
  const top = growth.subjects.slice(0, 5);
  const most = Math.max(1, ...top.map((s: Row) => s.n));
  const label = growth.days.map((d: Row) => `${weekday(d.date)} ${d.n}`).join(", ");
  return (
    <section className="card today-growth" aria-label="Growth this week">
      <div className="today-growth-part">
        <h2>Verified facts per day</h2>
        <div className="today-bars" role="img" aria-label={`Facts added per day: ${label}`}>
          {growth.days.map((d: Row, i: number) => (
            <div key={d.date} className="today-bar">
              <span className="num">{d.n || "–"}</span>
              <span className={`fill ${i === growth.days.length - 1 ? "today" : ""}`} style={{ height: `${Math.max(3, Math.round(d.n / max * 140))}px` }} />
              <span className="muted small">{weekday(d.date)}</span>
            </div>))}
        </div>
      </div>
      <div className="today-growth-part">
        <h2>Where it grew</h2>
        {top.map((s: Row) => (
          <a key={s.id} className="today-subject" href={/^[0-9a-f-]{36}$/.test(String(s.id)) ? `#/${ws}/wiki/${s.id}` : `#/${s.id}/wiki`}>
            <span className="row"><span className="grow">{s.name}</span><span className="num muted">{s.n}</span></span>
            <span className="track"><span style={{ width: `${Math.round(s.n / most * 100)}%` }} /></span>
          </a>))}
        {growth.subjects.length > top.length && <span className="muted small">and {growth.subjects.length - top.length} more areas</span>}
        {growth.subjects.length === 0 && <p className="muted">Nothing new this week yet.</p>}
      </div>
    </section>
  );
}

const weekday = (iso: string) => new Date(iso + "T12:00:00").toLocaleDateString(undefined, { weekday: "short" });

function NextGaps({ gaps, reload }: { gaps: Row[]; reload: () => void }) {
  return (
    <section className="card today-gaps" aria-label="Worth researching next">
      <h2>Worth researching next</h2>
      <span className="muted small">Gaps your pages point to that no verified claim covers yet</span>
      {gaps.map((g) => (
        <div key={g.id} className="today-gap">
          <div className="grow">
            <a href={`#/${g.workspace_id}/wiki/${g.id}`}><b>{g.title}</b></a>
            {g.gap_reason && <span className="muted small">{g.gap_reason}</span>}
          </div>
          <GapResearch ws={g.workspace_id} gap={g} job={g.gap_research} onStarted={reload} />
        </div>))}
    </section>
  );
}

function BehindTheScenes({ week, skill, scheduled, ws }: { week: Row; skill: Row | null; scheduled: Row; ws: string }) {
  const cand = skill?.summary?.variants?.candidate, base = skill?.summary?.variants?.baseline;
  const pct = (x?: Row) => Math.round(((x?.pass_rate ?? 0) as number) * 100);
  const n = (x: number, one: string, many: string) => `${x} ${x === 1 ? one : many}`;
  return (
    <section className="today-behind" aria-label="Behind the scenes">
      <b>Behind the scenes</b>
      <a href={`#/${ws}/studio`}>{n(week.research, "research run", "research runs")} this week</a>
      <a href={`#/${ws}/skills`}>{n(week.skills_live, "skill", "skills")} live
        {skill && cand && <> · best: {skill.name}, {pct(cand)}% of tests passed ({pct(base)}% without it)</>}</a>
      <a href={`#/${ws}/memory`}>{n(week.memories, "lesson", "lessons")} from experience · {n(week.reflections, "reflection", "reflections")}</a>
      {scheduled.count > 0 && <span>{n(scheduled.count, "run", "runs")} booked for later, the next <When at={scheduled.next_at} /></span>}
      <a className="push" href={`#/${ws}/engine`}>Engine room</a>
    </section>
  );
}

// --------------------------------------------------------------------------- ask

function Ask({ ws, lead, title, summary }: { ws: Row; lead: ReactNode; title: string; summary?: ReactNode }) {
  const [q, setQ] = useState("");
  const [typed, setTyped] = useState("");
  const [open, setOpen] = useState(false);
  const input = useRef<HTMLTextAreaElement>(null);
  useAutoGrow(input, q);
  const threads = useLoad(() => api.get<Row[]>("/threads"), []);

  useEffect(() => {
    const f = () => input.current?.focus();
    window.addEventListener(ASK_EVENT, f);
    return () => window.removeEventListener(ASK_EVENT, f);
  }, []);
  useEffect(() => {
    const t = setTimeout(() => setTyped(q.trim()), 200);
    return () => clearTimeout(t);
  }, [q]);
  const matches = useLoad(() => typed.length > 1 ? api.get<Row[]>(`/search?q=${encodeURIComponent(typed)}`)
    : Promise.resolve([]), [typed]);

  const submit = (e?: FormEvent) => {
    e?.preventDefault();
    if (q.trim().length < 3) return;
    startAsk(ws.id, q.trim());
  };
  // A long entry is a question, not a search, so the quick matches step aside.
  const showMatches = open && typed.length > 1 && typed.length <= 80 && (matches.data?.length ?? 0) > 0;
  // The same question asked twice is one place to pick up from.
  const recent = (threads.data ?? []).filter((t, i, all) =>
    all.findIndex((x) => x.title.trim().toLowerCase() === t.title.trim().toLowerCase()) === i).slice(0, 3);

  return (
    <section className="ask" aria-label="Ask">
      {lead}
      <h1 className="display">{title}</h1>
      {summary}
      <form className="askbar" onSubmit={submit} role="search">
        <svg aria-hidden="true" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
          <circle cx="11" cy="11" r="7" /><path d="m20 20-3.5-3.5" />
        </svg>
        <textarea ref={input} rows={1} value={q} placeholder="Ask anything, or search what you know" aria-label="Ask anything, or search what you know"
          onChange={(e) => { setQ(e.target.value); setOpen(true); }} onFocus={() => setOpen(true)}
          onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); submit(); } }}
          onBlur={() => setTimeout(() => setOpen(false), 150)} />
        <kbd>⌘K</kbd>
        {showMatches && (
          <ul className="matches" role="listbox">
            <li className="hint-row">Press Enter to start a conversation. Claude answers only from your reviewed claims.</li>
            {matches.data!.map((m) => (
              <li key={m.type + m.id}>
                <a href={matchLink(m)}><Badge tone={m.type === "topic" ? "info" : "muted"}>{m.type}</Badge>
                  <span className="grow">{m.label}</span></a>
              </li>
            ))}
          </ul>
        )}
      </form>
      {recent.length > 0 && (
        <div className="recent-convs" aria-label="Recent conversations">
          <span className="muted small">Pick up where you left off</span>
          {recent.map((t) => (
            <a key={t.id} className="chip-btn" href={`#/${ws.id}/ask/${t.id}`} title={t.title}><span className="tl">{t.title}</span></a>))}
        </div>
      )}
    </section>
  );
}

function matchLink(m: Row): string {
  switch (m.type) {
    case "topic": return `#/${m.workspace_id}/wiki/${m.id}`;
    case "skill": return `#/${m.workspace_id}/skills/${m.id}`;
    case "project": return `#/${m.workspace_id}/project/${m.id}`;
    default: return `#/${m.workspace_id}/knowledge/${m.id}`;
  }
}

// --------------------------------------------------------------------------- tiles

/** One line on the work in hand, so a run you started or retried is visible from here. Runs booked for later are
 *  not work in hand: they are named under Behind the scenes. */
function AtWork({ ws }: { ws: string }) {
  const running = useLive().length;
  const worker = useLoad(() => api.get<Row>("/worker"), []);
  usePoll(worker.reload, 15000);
  const waiting = worker.data?.queue?.length ?? 0;
  if (!running && !waiting) return null;
  const parts = [running && `${running} running`, waiting && `${waiting} waiting in the queue`].filter(Boolean).join(", ");
  return (
    <a className="card review-strip at-work" href={`#/${ws}/engine`}>
      <span className="grow"><b>Agents at work: {parts}</b>
        <span className="muted"> · the Engine room shows each one and what comes next.</span></span>
      <span className="button small">See the queue</span>
    </a>
  );
}

function Decisions({ items, ws }: { items: Row[]; ws: string }) {
  return (
    <section className="card decisions">
      <div className="card-head">
        <h2>Needs your decision</h2>
        <a className="head-link" href={`#/${ws}/reviews`}>{items.length ? `${items.length} open` : "Reviews"}</a>
      </div>
      {items.slice(0, 4).map((i, n) => <DecisionRow key={i.id} item={i} ws={ws} primary={n === 0} />)}
      {items.length === 0 && <p className="muted quiet">Nothing is waiting for you. Agents only propose; you'll see
        their findings, skill candidates and reflections here.</p>}
      {items.length > 4 && <a className="more" href={`#/${ws}/reviews`}>See all {items.length}</a>}
    </section>
  );
}

