import { useEffect, useMemo, useRef, useState, type KeyboardEvent as ReactKeyboardEvent, type PointerEvent as ReactPointerEvent } from "react";
import { api, type Row, TERMINAL } from "./api";
import { AgentNote, clock, LiveText, useElapsed, useLive } from "./live";
import { money, plain, tidyTitle, toast, useLoad, usePoll } from "./ui";
import { duration } from "./pages/Worker";

/* The Engine room's console: what the running agent and its helpers are doing, step by step.

   Two layers. Finished steps come from the run's story (services/trail.py), refreshed whenever the job's event
   stream says something new was saved. Under them, "Live now" shows one line per working agent from the live
   snapshot (runtime/live.py); an agent that is writing gets a pane that follows its newest words. Between runs the
   console stays and says why it is quiet. */

const GROUPS = {
  say: ["note", "owner"],
  tools: ["search", "read", "knowledge", "tool", "helper"],
  findings: ["result", "verdict", "batch"],
  system: ["session", "wait", "done"],
} as const;
type Group = keyof typeof GROUPS;
const GROUP_LABEL: Record<Group, string> = { say: "What they say", tools: "Tool calls", findings: "Findings", system: "Start and finish" };
const ALL_GROUPS = Object.keys(GROUPS) as Group[];
const groupOf = (kind: string): Group => ALL_GROUPS.find((g) => (GROUPS[g] as readonly string[]).includes(kind)) ?? "system";
const FOLDABLE = new Set(["search", "read", "knowledge", "tool"]);
const KEEP_OPEN = 3; // a working agent's newest tool steps stay unfolded
const NOTE_KINDS = ["research", "maintenance"];
const TAKES_NOTES = ["draft", "queued", "running", "paused"];
const COLORS = 8;
const PANE_KEY = "console.pane";

const hms = (ts?: string | number | null) => ts ? new Date(ts).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false }) : "";
const size = (n?: number | null) => n == null ? "" : n < 1000 ? `${n} B` : `${(n / 1000).toFixed(1)} kB`;
const took = (s?: number | null) => s == null ? "" : s < 10 ? `${s.toFixed(1)} s` : s < 60 ? `${Math.round(s)} s` : clock(s);
const toolName = (t?: string) => (t ?? "").replace(/^mcp__intelligence__/, "");
const isMain = (key: string) => key === "main" || key.startsWith("main:");
const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

type Agent = Row & { key: string; label: string; color: number };
type Line =
  | { type: "step"; st: Row }
  | { type: "fold"; id: string; agent: string; steps: Row[] }
  | { type: "you"; n: Row; ts: number };

/** The story's agents with short console labels: the lead keeps its name, helpers go by role ("Researcher 2"). */
function agentsOf(story?: Row): Agent[] {
  const list: Row[] = story?.agents ?? [];
  const roles: Record<string, number> = {};
  list.forEach((a) => { if (!isMain(a.id)) roles[a.role] = (roles[a.role] ?? 0) + 1; });
  const seen: Record<string, number> = {};
  return list.map((a, i) => {
    let label = a.name;
    if (!isMain(a.id)) {
      seen[a.role] = (seen[a.role] ?? 0) + 1;
      label = roles[a.role] > 1 ? `${a.role} ${seen[a.role]}` : a.role;
    }
    return { ...a, key: a.id, label, color: i % COLORS };
  });
}

function buildLines(story: Row | undefined, agents: Agent[], o: { groups: Set<Group>; agent: string | null; q: string; open: Set<string> }): Line[] {
  if (!story) return [];
  const steps: Row[] = story.steps ?? [];
  const status: Record<string, string> = Object.fromEntries(agents.map((a) => [a.key, a.status]));
  const q = o.q.trim().toLowerCase();
  // Fold an agent's older tool steps into one line, unless you are looking at that agent or searching.
  const folded = new Map<number, string>();
  const foldSteps: Record<string, Row[]> = {};
  if (!o.agent && !q) {
    const byAgent: Record<string, Row[]> = {};
    steps.forEach((st) => { if (FOLDABLE.has(st.kind) && !st.error) (byAgent[st.agent] ??= []).push(st); });
    for (const [ag, list] of Object.entries(byAgent)) {
      const fold = list.slice(0, Math.max(0, list.length - (status[ag] === "running" ? KEEP_OPEN : 0)));
      const id = `fold:${ag}`;
      if (fold.length < 3 || o.open.has(id)) continue;
      fold.forEach((st) => folded.set(st.seq, id));
      foldSteps[id] = fold;
    }
  }
  const t0 = story.t0 ? new Date(story.t0).getTime() : 0;
  const yous: Line[] = (story.notes ?? []).filter((n: Row) => !n.with_request).map((n: Row) => ({ type: "you", n, ts: t0 + n.t * 1000 }));
  const showYou = o.groups.has("say") && (!o.agent || isMain(o.agent)) && !q;
  const out: Line[] = [];
  const placed = new Set<string>();
  let yi = 0;
  for (const st of steps) {
    const at = new Date(st.ts).getTime();
    while (yi < yous.length && (yous[yi] as { ts: number }).ts <= at) { if (showYou) out.push(yous[yi]); yi++; }
    const f = folded.get(st.seq);
    if (f) {
      if (!placed.has(f) && o.groups.has("tools")) out.push({ type: "fold", id: f, agent: st.agent, steps: foldSteps[f] });
      placed.add(f);
      continue;
    }
    if (!o.groups.has(groupOf(st.kind))) continue;
    if (o.agent && st.agent !== o.agent) continue;
    if (q && !`${st.verb} ${st.text} ${st.who} ${st.detail ?? ""} ${st.tool ?? ""}`.toLowerCase().includes(q)) continue;
    out.push({ type: "step", st });
  }
  if (showYou) out.push(...yous.slice(yi));
  return out;
}

// --------------------------------------------------------------------------- the console as the Engine room shows it

export function EngineConsole({ ws, worker, status }: { ws: string; worker?: Row; status?: Row }) {
  const running = useLive();
  const [pick, setPick] = useState<string | null>(null);
  const job = running.find((j) => j.id === pick) ?? running[0];
  if (!job) return <IdleConsole worker={worker} status={status} />;
  const typical = (worker?.current ?? []).find((c: Row) => c.id === job.id)?.typical_s;
  const others = running.filter((j) => j.id !== job.id);
  return (
    <section className="con-wrap" aria-label="Running now">
      <ConsoleHead job={job} ws={ws} typical={typical} />
      {others.length > 0 && (
        <div className="con-also" role="group" aria-label="Also running">
          <span className="muted small">Also running</span>
          {others.map((j) => <AlsoChip key={j.id} j={j} onPick={() => setPick(j.id)} />)}
        </div>
      )}
      <Console key={job.id} job={job} ws={ws} status={status} />
    </section>
  );
}

function AlsoChip({ j, onPick }: { j: Row; onPick: () => void }) {
  const secs = useElapsed(j.started_at);
  return (
    <button type="button" className="con-also-chip" onClick={onPick} title="Show this run in the console">
      <span className="live-dot sm" aria-hidden="true" /><b>{j.agent}</b>
      <span className="t">{tidyTitle(j.title)}</span><span className="mono">{clock(secs)}</span>
    </button>
  );
}

function ConsoleHead({ job, ws, typical }: { job: Row; ws: string; typical?: number }) {
  const secs = useElapsed(job.started_at);
  const [busy, setBusy] = useState(false);
  return (
    <header className="con-head">
      <div className="con-head-t">
        <p className="live-kicker"><span className="live-dot" aria-hidden="true" /> Running now · {job.agent}</p>
        <h2>{tidyTitle(job.title)}</h2>
        {(job.topic || job.started_at) && <p className="muted small">
          {job.topic && <a href={`#/${job.workspace_id}/wiki/${job.topic.id}`}>{job.topic.title}</a>}
          {job.topic && job.started_at && " · "}{job.started_at && <>started {hms(job.started_at)}</>}</p>}
      </div>
      <dl className="con-facts">
        <div><dt>Elapsed</dt><dd>{clock(secs)}</dd></div>
        {typical ? <div><dt>Usually</dt><dd>~{duration(typical)}</dd></div> : null}
        <div><dt>Cost so far</dt><dd>{money(job.notional_cost_usd)}</dd></div>
      </dl>
      <div className="row con-head-acts">
        <a className="button small" href={`#/${job.workspace_id ?? ws}/studio/${job.id}`}>Open the run</a>
        <button type="button" className="small bad" disabled={busy || job.status === "cancel_requested"} onClick={async () => {
          setBusy(true);
          await api.post(`/jobs/${job.id}/cancel`).catch(() => undefined);
          setBusy(false);
        }}>{job.status === "cancel_requested" ? "Stopping…" : "Stop"}</button>
      </div>
    </header>
  );
}

// --------------------------------------------------------------------------- the console itself

export function Console({ job, ws, status }: { job: Row; ws: string; status?: Row }) {
  const story = useLoad(() => api.get(`/jobs/${job.id}/story`), [job.id]);
  const { reload } = story;
  usePoll(reload, 5000);
  const [raw, setRaw] = useState<Row[]>([]);
  const [view, setView] = useState<"readable" | "raw">("readable");
  const [groups, setGroups] = useState<Set<Group>>(() => new Set(ALL_GROUPS));
  const [q, setQ] = useState("");
  const [agentSel, setAgentSel] = useState<string | null>(null);
  const [open, setOpen] = useState<Set<string>>(new Set());
  const [openSeq, setOpenSeq] = useState<number | null>(null);
  const [follow, setFollow] = useState(true);
  const [popped, setPopped] = useState(false);
  const [paneH, setPaneH] = useState(() => Number(localStorage.getItem(PANE_KEY)) || 330);
  const scroller = useRef<HTMLDivElement>(null);

  // New steps arrive through the job's event stream: each saved event refreshes the story, at most twice a second.
  const ready = !!story.data;
  const firstSeq = useRef(0);
  if (ready && !firstSeq.current) firstSeq.current = Math.max(1, ...(story.data!.steps ?? []).map((s: Row) => s.seq));
  useEffect(() => {
    if (!ready) return;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const es = new EventSource(`/api/jobs/${job.id}/stream?after=${firstSeq.current}`);
    es.addEventListener("job", (m) => {
      const ev = JSON.parse((m as MessageEvent).data);
      setRaw((xs) => (xs.some((x) => x.seq === ev.seq) ? xs : [...xs, ev].slice(-500)));
      if (!timer) timer = setTimeout(() => { timer = undefined; reload(); }, 500);
    });
    es.addEventListener("status", (m) => {
      const st = JSON.parse((m as MessageEvent).data);
      if (!st || TERMINAL.has(st.status)) { es.close(); reload(); }
    });
    return () => { es.close(); clearTimeout(timer); };
  }, [ready, job.id, reload]);

  // The raw view starts with the last events already saved.
  useEffect(() => {
    if (view !== "raw") return;
    api.get<Row[]>(`/jobs/${job.id}/events?after=${Math.max(0, firstSeq.current - 200)}`).then((evs) =>
      setRaw((xs) => { const have = new Set(xs.map((x) => x.seq)); return [...evs.filter((e) => !have.has(e.seq)), ...xs].sort((a, b) => a.seq - b.seq).slice(-500); }))
      .catch(() => undefined);
  }, [view, job.id]);

  const agents = useMemo(() => agentsOf(story.data), [story.data]);
  const byKey = useMemo(() => Object.fromEntries(agents.map((a) => [a.key, a])), [agents]);
  const lines = useMemo(() => buildLines(story.data, agents, { groups, agent: agentSel, q, open }), [story.data, agents, groups, agentSel, q, open]);

  // Follow the newest line, until you scroll up to read.
  useEffect(() => {
    const el = scroller.current;
    if (el && follow) el.scrollTop = el.scrollHeight;
  }, [lines, raw, view, follow]);
  const onScroll = () => {
    const el = scroller.current;
    if (!el) return;
    const atEnd = el.scrollHeight - el.scrollTop - el.clientHeight < 32;
    if (atEnd !== follow) setFollow(atEnd);
  };

  useEffect(() => {
    if (!popped) return;
    const esc = (e: KeyboardEvent) => e.key === "Escape" && setPopped(false);
    document.addEventListener("keydown", esc);
    return () => document.removeEventListener("keydown", esc);
  }, [popped]);

  const toggleGroup = (g: Group) => setGroups((s) => { const n = new Set(s); if (n.has(g)) n.delete(g); else n.add(g); return n; });
  const toggleFold = (id: string) => setOpen((s) => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n; });
  const setPane = (h: number) => { const v = Math.max(140, Math.min(720, Math.round(h))); setPaneH(v); localStorage.setItem(PANE_KEY, String(v)); };

  const s = story.data;
  const working = useMemo(() => nowOf(job, agents), [job, agents]);
  const waiting = working.filter((w) => w.waitingFor > 0).length;
  const staged = agents.reduce((n, a) => n + Number(a.findings ?? 0), 0);
  const steps: number = (s?.steps ?? []).length;
  // A run with no steps yet whose agent is already writing (an article): the empty list steps aside and
  // the writing gets the whole console.
  const quiet = !!s && view !== "raw" && lines.length === 0 && !q && !agentSel && groups.size === ALL_GROUPS.length
    && working.some((w) => !w.waitingFor && w.live?.doing === "writing" && !!w.live.text?.trim());

  return (
    <section className={`con${popped ? " popped" : ""}`} aria-label="Agent console">
      <div className="con-bar">
        <div className="con-seg" role="group" aria-label="View">
          <button type="button" aria-pressed={view === "readable"} onClick={() => setView("readable")}>Readable</button>
          <button type="button" aria-pressed={view === "raw"} onClick={() => setView("raw")}>Raw events</button>
        </div>
        {view === "readable" && <div className="con-chips" role="group" aria-label="Show">
          {ALL_GROUPS.map((g) => <button key={g} type="button" className="con-chip" aria-pressed={groups.has(g)} onClick={() => toggleGroup(g)}>{GROUP_LABEL[g]}</button>)}
        </div>}
        <span className="grow" />
        {view === "readable" && <input className="con-find" type="search" placeholder="Filter lines" aria-label="Filter lines" value={q} onChange={(e) => setQ(e.target.value)} />}
        <button type="button" className={`con-ghost${follow ? " on" : ""}`} aria-pressed={follow} onClick={() => setFollow(!follow)}>{follow ? "● Following" : "Follow"}</button>
        <button type="button" className="con-ghost" aria-pressed={popped} onClick={() => setPopped(!popped)}>{popped ? "Close" : "Pop out"}</button>
      </div>

      <div className="con-body">
        <nav className="con-rail" aria-label="Agents in this run">
          <h4>Agents in this run</h4>
          <ul>
            <li><button type="button" className="con-ag" aria-pressed={!agentSel} onClick={() => setAgentSel(null)}>
              <span className="dot" style={{ background: "var(--c-text)" }} />
              <span><span className="n">All activity</span><span className="s">{plural(steps, "step")}{working.length ? ` · ${working.length - waiting} working${waiting ? `, ${waiting} waiting` : ""}` : ""}</span></span>
            </button></li>
            {agents.map((a) => <li key={a.key}><RailAgent a={a} now={working.find((w) => w.a.key === a.key)} steps={(s?.steps ?? []).filter((x: Row) => x.agent === a.key).length}
              on={agentSel === a.key} onPick={() => setAgentSel(agentSel === a.key ? null : a.key)} /></li>)}
          </ul>
          {s && s.available?.length > 0 && <p className="con-later">Also available to the lead, not started: <span>{s.available.join(", ").toLowerCase()}</span></p>}
        </nav>

        <div className={`con-col${quiet ? " quiet" : ""}`} style={{ ["--pane" as string]: `${paneH}px` }}>
          <div className="con-stream" ref={scroller} onScroll={onScroll} tabIndex={0} aria-label={view === "raw" ? "Raw events" : "Console lines, oldest first"}>
            {!s ? <p className="con-empty">{story.error ?? "Loading the run…"}</p>
              : view === "raw" ? <RawEvents events={raw} />
                : lines.length === 0 ? <p className="con-empty">{q || agentSel || groups.size < ALL_GROUPS.length ? "No lines match." : quiet ? "No steps: it writes in one go, below." : "Waiting for the first step…"}</p>
                  : <ol className="con-lines">{lines.map((l) => l.type === "fold"
                    ? <FoldLine key={l.id} l={l} a={byKey[l.agent]} onOpen={() => toggleFold(l.id)} />
                    : l.type === "you" ? <YouLine key={`n${l.n.id}`} n={l.n} ts={l.ts} />
                      : <StepLine key={l.st.seq} st={l.st} a={byKey[l.st.agent]} open={openSeq === l.st.seq}
                        onOpen={() => { const opening = openSeq !== l.st.seq; setOpenSeq(opening ? l.st.seq : null); if (opening) setFollow(false); }} onOnly={() => { setAgentSel(l.st.agent); setOpenSeq(null); }} />)}
                  </ol>}
          </div>
          <LiveZone job={job} ws={ws} working={working} paneH={paneH} setPane={setPane} quiet={quiet} />
        </div>
      </div>

      {NOTE_KINDS.includes(job.kind) && TAKES_NOTES.includes(job.status) && <NoteInput job={job} onSent={reload} />}
      <div className="con-status" role="status">
        <span><b>{working.length - waiting}</b> working{waiting ? <>, <b>{waiting}</b> waiting</> : null}</span>
        {(job.steps ?? 0) > 0 && <span><b>{job.steps}</b> {job.steps === 1 ? "tool call" : "tool calls"}</span>}
        {s && s.counts.searches > 0 && <span><b>{s.counts.searches}</b> {s.counts.searches === 1 ? "search" : "searches"}</span>}
        {s && s.counts.reads > 0 && <span><b>{s.counts.reads}</b> {s.counts.reads === 1 ? "page" : "pages"} read</span>}
        {staged > 0 && <span><b>{staged}</b> {staged === 1 ? "claim" : "claims"} staged</span>}
        {s && s.counts.failed > 0 && <span className="con-bad"><b>{s.counts.failed}</b> failed {s.counts.failed === 1 ? "fetch" : "fetches"}</span>}
        {Number(job.notional_cost_usd) > 0 && <span><b>{money(job.notional_cost_usd)}</b> so far</span>}
        <Usage status={status} />
      </div>
    </section>
  );
}

function Usage({ status, sep }: { status?: Row; sep?: boolean }) {
  const snaps = Object.entries((status?.rate_limits ?? {}) as Record<string, Row>).filter(([, v]) => v?.utilization != null);
  if (!snaps.length) return null;
  const [k, v] = snaps.sort((a, b) => b[1].utilization - a[1].utilization)[0];
  const label: Record<string, string> = { five_hour: "the 5-hour window", seven_day: "the week", seven_day_opus: "the week (Opus)" };
  return <span>{sep && " · "}usage <b>{Math.round(v.utilization * 100)}%</b> of {label[k] ?? k.replace(/_/g, " ")}</span>;
}

type Now = { a: Agent; live?: Row; waitingFor: number };

/** Every working agent with what it is doing now. The lead counts as waiting while helpers work and it has nothing
    of its own going on: its last step started them, or the story says it is waiting for them. */
function nowOf(job: Row, agents: Agent[]): Now[] {
  const working = agents.filter((a) => a.status === "running");
  const helpers = working.filter((a) => !isMain(a.key)).length;
  return working.map((a) => {
    const live = liveOf(job, a, agents);
    const waitsOpen = !!a.waits?.length && a.waits[a.waits.length - 1][1] == null;
    const idle = !live || live.tool === "Agent" || live.tool === "Task" || waitsOpen;
    return { a, live, waitingFor: isMain(a.key) && helpers > 0 && idle ? helpers : 0 };
  });
}

/** What one agent is doing right now, from the live snapshot. */
function liveOf(job: Row, a: Agent, agents: Agent[]): Row | undefined {
  const live = job.live;
  if (!live || a.status !== "running") return undefined;
  const entries: Row[] = live.agents ?? [{ id: live.agent, doing: live.doing, text: live.text, words: live.words }];
  const mainNow = agents.find((x) => isMain(x.key) && x.status === "running");
  return entries.find((e) => (e.id === "main" ? mainNow?.key === a.key : e.id === a.key));
}

function RailAgent({ a, now, steps, on, onPick }: { a: Agent; now?: Now; steps: number; on: boolean; onPick: () => void }) {
  const live = now?.live;
  const state = a.status === "running"
    ? `${now?.waitingFor ? `Waiting for ${plural(now.waitingFor, "helper")}` : live ? live.doing.split(":")[0].replace(/^./, (c: string) => c.toUpperCase()) : "Working"} · ${plural(steps, "step")}`
    : a.status === "completed" ? `Finished${a.to != null && a.from != null ? ` in ${clock(a.to - a.from)}` : ""}${a.findings ? ` · ${plural(a.findings, "claim")} staged` : ""}`
      : `${String(a.status).replace(/^./, (c) => c.toUpperCase())}`;
  const desc = a.name !== a.label ? a.name : a.brief;
  return (
    <button type="button" className="con-ag" aria-pressed={on} onClick={onPick} title={on ? "Show every agent" : `Show only ${a.label}`}>
      <span className={`dot${a.status === "running" ? " on" : ""}`} style={{ background: `var(--a${a.color})` }} />
      <span><span className="n" style={{ color: `var(--a${a.color})` }}>{a.label}</span>{desc && <span className="d">{desc}</span>}<span className="s">{state}</span></span>
    </button>
  );
}

// --------------------------------------------------------------------------- lines

function Who({ a, fallback }: { a?: Agent; fallback?: string }) {
  return <span className="who" style={{ color: a ? `var(--a${a.color})` : undefined }}>{a?.label ?? fallback ?? ""}</span>;
}

function StepLine({ st, a, open, onOpen, onOnly }: { st: Row; a?: Agent; open: boolean; onOpen: () => void; onOnly: () => void }) {
  const said = st.kind === "note";
  const pending = st.tool && st.took == null && !st.error && FOLDABLE.has(st.kind);
  const meta = st.error ? took(st.took) : st.took != null ? [size(st.size), took(st.took)].filter(Boolean).join(" · ") : "";
  let body;
  if (said) body = <AgentNote text={st.text} />;
  else if (st.kind === "owner") body = <>read your note <span className="ok">✓</span></>;
  else if (st.kind === "helper") body = <>started <span className="arg">{st.text}</span></>;
  else {
    const label = st.tool && FOLDABLE.has(st.kind) ? toolName(st.tool) : st.verb;
    // A page whose title we know is named by it; the address stays next to it.
    const what = st.kind === "read" && st.title
      ? <><span className="ttl">{plain(st.title)}</span> <span className="arg">· {st.host ?? plain(st.text)}</span></>
      : st.text && <span className="arg">{plain(st.text)}</span>;
    body = <><span className="tool">{st.error && FOLDABLE.has(st.kind) ? `${label} failed` : label}</span> {what}
      {st.error && <span className="err-t"> · {st.error}</span>}
      {st.got && !st.error && st.kind === "read" && <span className="got">{plain(st.got)}</span>}</>;
  }
  return (
    <li className={`ln${said ? " said" : ""}${st.error ? " err" : ""}${open ? " sel" : ""}`} style={said && a ? { color: `var(--a${a.color})` } : undefined}>
      {/* The time is the toggle for keyboards; the whole row answers a click. */}
      <div className="ln-row" onClick={(e) => { if (!(e.target as HTMLElement).closest("a, button")) onOpen(); }}>
        <button type="button" className="ln-t" aria-expanded={open} aria-label={`${hms(st.ts)}: ${open ? "close" : "open"} this step`} onClick={onOpen}>{hms(st.ts)}</button>
        <Who a={a} fallback={st.who} />
        <div className="b">{body}</div>
        <span className="m">{pending ? <><span className="spin" aria-hidden="true" />running</> : meta}</span>
      </div>
      {open && <Inspect st={st} a={a} onOnly={onOnly} />}
    </li>
  );
}

function Inspect({ st, a, onOnly }: { st: Row; a?: Agent; onOnly: () => void }) {
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => { box.current?.scrollIntoView({ block: "nearest" }); }, []);
  const asked = st.detail ? String(st.detail).replace(/^Asked:\s*/, "") : st.kind === "search" ? st.text : null;
  return (
    <div className="con-inspect" ref={box}>
      <dl>
        <dt>Agent</dt><dd><b style={{ color: a ? `var(--a${a.color})` : undefined }}>{a?.label ?? st.who}</b>{a && a.name !== a.label && <> · {a.name}</>}</dd>
        <dt>Step</dt><dd>{st.verb}{st.tool && <> · <span className="mono">{toolName(st.tool)}</span></>} · {hms(st.ts)}{st.took != null && <>, took {took(st.took)}</>}</dd>
        {asked && <><dt>Asked for</dt><dd><pre className="con-code">{plain(asked)}</pre></dd></>}
        {st.url && <><dt>Address</dt><dd className="mono">{st.url}</dd></>}
        {st.title && <><dt>Page</dt><dd>{plain(st.title)}</dd></>}
        {st.size != null && <><dt>Got back</dt><dd>{Number(st.size).toLocaleString()} characters{st.got ? ". It began:" : ". Only the size was kept for this step."}
          {st.got && <pre className="con-code">{st.got}</pre>}</dd></>}
        {st.kind === "note" && st.text?.length >= 1500 && <><dt>Note</dt><dd>Long notes are kept in part.</dd></>}
        {st.error && <><dt>Error</dt><dd className="err-t">{st.error}</dd></>}
        <dt>Event</dt><dd className="mono">#{st.seq}</dd>
      </dl>
      <div className="row">
        <button type="button" className="small" onClick={onOnly}>Show only {a?.label ?? st.who}</button>
        {st.url && <a className="button small" href={st.url} target="_blank" rel="noreferrer">Open the page</a>}
        <button type="button" className="small" onClick={() => navigator.clipboard?.writeText(JSON.stringify(st, null, 2)).then(() => toast("Copied"))}>Copy as JSON</button>
      </div>
    </div>
  );
}

function FoldLine({ l, a, onOpen }: { l: Extract<Line, { type: "fold" }>; a?: Agent; onOpen: () => void }) {
  const searches = l.steps.filter((s) => s.kind === "search").length, reads = l.steps.filter((s) => s.kind === "read").length;
  const parts = [searches && plural(searches, "search", "searches"), reads && plural(reads, "page") + " read"].filter(Boolean).join(", ");
  const last = l.steps[l.steps.length - 1];
  return (
    <li className="ln fold">
      <div className="ln-row">
        <time>{hms(l.steps[0].ts)}</time><Who a={a} />
        <span className="b"><button type="button" onClick={onOpen}>▸ {plural(l.steps.length, a?.status === "running" ? "earlier step" : "step")}{parts && `: ${parts}`}</button></span>
        <span className="m">until {hms(last.ts)}</span>
      </div>
    </li>
  );
}

function YouLine({ n, ts }: { n: Row; ts: number }) {
  const state = n.status === "read" ? "read" : n.status === "missed" ? "not read" : "sent";
  return (
    <li className="ln you">
      <div className="ln-row">
        <time>{hms(ts)}</time><span className="who">you</span>
        <span className="b">Note: {n.text}</span><span className="m">{state}</span>
      </div>
    </li>
  );
}

function RawEvents({ events }: { events: Row[] }) {
  if (!events.length) return <p className="con-empty">Loading the stored events…</p>;
  return <pre className="con-raw">{events.map((e) => JSON.stringify({ seq: e.seq, type: e.type, agent: e.agent, data: e.data })).join("\n")}</pre>;
}

// --------------------------------------------------------------------------- live now

/** Seconds an agent has spent on what it is doing: the snapshot's figure, counted on locally between snapshots. */
function useFor(key: string, forS: number | undefined): number | undefined {
  const at = useRef<{ key: string; v?: number; t: number }>({ key, v: forS, t: Date.now() });
  if (at.current.key !== key || at.current.v !== forS) at.current = { key, v: forS, t: Date.now() };
  const [, tick] = useState(0);
  useEffect(() => { const t = setInterval(() => tick((x) => x + 1), 1000); return () => clearInterval(t); }, []);
  return forS == null ? undefined : forS + (Date.now() - at.current.t) / 1000;
}

function LiveZone({ job, ws, working, paneH, setPane, quiet }: { job: Row; ws: string; working: Now[]; paneH: number; setPane: (h: number) => void; quiet: boolean }) {
  // Order: writing first, then whoever was active most recently, then those waiting.
  const rows = [...working].sort((x, y) => rank(x) - rank(y));
  const drag = useRef<{ y: number; h: number } | null>(null);
  const onDown = (e: ReactPointerEvent<HTMLButtonElement>) => {
    drag.current = { y: e.clientY, h: paneH };
    e.currentTarget.setPointerCapture(e.pointerId);
  };
  const onMove = (e: ReactPointerEvent<HTMLButtonElement>) => { if (drag.current) setPane(drag.current.h - (e.clientY - drag.current.y)); };
  const onKey = (e: ReactKeyboardEvent<HTMLButtonElement>) => {
    if (e.key === "ArrowUp") { e.preventDefault(); setPane(paneH + 40); }
    if (e.key === "ArrowDown") { e.preventDefault(); setPane(paneH - 40); }
  };
  return (
    <section className="con-live" aria-label="Live now" style={quiet ? undefined : { height: paneH }}>
      {!quiet && <button type="button" className="con-grab" aria-label="Resize the live output: arrow up for more room, arrow down for less"
        title="Drag to give the live output more or less room" onPointerDown={onDown} onPointerMove={onMove}
        onPointerUp={() => { drag.current = null; }} onPointerCancel={() => { drag.current = null; }}
        onLostPointerCapture={() => { drag.current = null; }} onKeyDown={onKey}><span /></button>}
      <h4><span className="live-dot sm" aria-hidden="true" /><span>Live now</span><span>one line per working agent · words appear as they are written</span></h4>
      {rows.length === 0 && <div className="lv"><time /><span className="who" /><span className="b">{job.live ? "thinking" : "starting the session"}</span><span className="m" /></div>}
      {rows.map(({ a, live, waitingFor }) => <LiveRow key={a.key} a={a} live={live} ws={ws} job={job} paneH={paneH} setPane={setPane} waitingFor={waitingFor} />)}
    </section>
  );
}

const rank = ({ live: l, waitingFor }: Now) => waitingFor || !l ? 3 : l.doing === "writing" && l.text?.trim() ? 0 : 1 + Math.min(1, (l.seen_s ?? 0) / 600);

function LiveRow({ a, live, ws, job, paneH, setPane, waitingFor }: { a: Agent; live?: Row; ws: string; job: Row; paneH: number; setPane: (h: number) => void; waitingFor: number }) {
  const forS = useFor(`${a.key}:${live?.doing}`, live?.for_s);
  const [frozen, setFrozen] = useState<string | null>(null);
  const writing = !waitingFor && live?.doing === "writing" && !!live.text?.trim();
  const [verb, ...rest] = (waitingFor ? `waiting: for ${plural(waitingFor, "helper")}` : live?.doing ?? "working").split(":");
  const target = rest.join(":").trim();
  const busy = !waitingFor && !writing && live && live.doing !== "thinking";
  const big = paneH >= 600;
  return (
    <div className={`lv${waitingFor ? " idle" : ""}${writing ? " writing" : ""}`} style={{ color: `var(--a${a.color})` }}>
      <time>{live && forS != null ? hms(Date.now() - forS * 1000) : ""}</time>
      <span className="who">{a.label}</span>
      <span className="b" title={target ? `${verb}: ${target}` : undefined}>{verb}{target && <span className="arg"> · {target}</span>}{writing && live?.words ? <span className="arg"> · {plural(live.words, "word")} so far</span> : null}</span>
      <span className="m">{busy && <span className="spin" aria-hidden="true" />}{forS != null ? clock(forS) : ""}</span>
      {writing && (
        <div className="con-pane">
          <div className="con-pane-out">
            <LiveText text={frozen ?? live!.text} fill />
          </div>
          <div className="con-pane-foot">
            <span>{frozen ? "Paused · new words wait until you carry on" : "Following the newest words · formatted as it writes"}</span>
            <span className="grow" />
            <button type="button" aria-pressed={!!frozen} onClick={() => setFrozen(frozen ? null : live!.text)}>{frozen ? "Carry on" : "Pause"}</button>
            <button type="button" aria-pressed={big} onClick={() => setPane(big ? 330 : 720)}>{big ? "Smaller" : "Expand"}</button>
            <a className="button" href={`#/${job.workspace_id ?? ws}/studio/${job.id}`}>Open everything it wrote</a>
          </div>
        </div>
      )}
    </div>
  );
}

// --------------------------------------------------------------------------- notes and idle

function NoteInput({ job, onSent }: { job: Row; onSent: () => void }) {
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const send = async () => {
    if (text.trim().length < 2) return;
    setBusy(true);
    try {
      await api.post(`/jobs/${job.id}/notes`, { text: text.trim() });
      setText("");
      toast("Note sent. The lead reads it at its next step.");
      onSent();
    } catch (e) {
      toast(String((e as Error).message ?? e), true);
    } finally { setBusy(false); }
  };
  return (
    <form className="con-say" onSubmit={(e) => { e.preventDefault(); send(); }}>
      <label htmlFor={`note-${job.id}`} title="A note for the lead agent">›</label>
      <input id={`note-${job.id}`} type="text" value={text} maxLength={2000} onChange={(e) => setText(e.target.value)}
        placeholder="Add a note for the lead agent" disabled={busy} />
      <span className="hint">Read at its next step. It can change course.</span>
      <button type="submit" disabled={busy || text.trim().length < 2}>Send</button>
    </form>
  );
}

function IdleConsole({ worker, status }: { worker?: Row; status?: Row }) {
  const last: Row | undefined = worker?.recent?.[0];
  const next: Row | undefined = worker?.queue?.[0];
  const later: Row | undefined = worker?.scheduled?.[0];
  const beat: string | undefined = worker?.workers?.[0]?.seen_at;
  const ago = useElapsed(beat);
  const on = (worker?.workers?.length ?? 0) > 0;
  return (
    <section className="con-wrap" aria-label="Nothing running">
      <header className="con-head">
        <div className="con-head-t">
          <p className="live-kicker quiet">Nothing running</p>
          <h2>{next ? "About to take the next job" : later ? "Waiting for the next scheduled job" : "The engine is quiet"}</h2>
        </div>
      </header>
      <div className="con">
        <div className="con-idle" role="status">
          <div><span className="k">last</span>{last ? <span><a href={`#/${last.workspace_id}/studio/${last.id}`}>{tidyTitle(last.title)}</a> · {last.status === "failed" ? "failed" : "finished"} {hms(last.finished_at)}{last.took_s != null && ` · took ${duration(last.took_s)}`} · {money(last.notional_cost_usd)}</span> : <span>nothing has run yet</span>}</div>
          <div><span className="k">next</span>{next ? <span><a href={`#/${next.workspace_id}/studio/${next.id}`}>{tidyTitle(next.title)}</a> · {next.eta_s < 10 ? "starting now" : `in ~${duration(next.eta_s)}`}</span>
            : later ? <span><a href={`#/${later.workspace_id}/studio/${later.id}`}>{tidyTitle(later.title)}</a> · not before {hms(later.run_after)}</span> : <span>nothing queued</span>}</div>
          <div><span className="k">engine</span><span>{on ? <>worker on · heartbeat {Math.round(ago)} s ago</> : worker ? <span className="con-bad">no worker running · start one with python -m intelligence worker</span> : "checking the worker…"}
            <Usage status={status} sep /></span></div>
        </div>
      </div>
    </section>
  );
}
