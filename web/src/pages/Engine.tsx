import { useState } from "react";
import { api, type Row, TERMINAL } from "../api";
import type { PageProps } from "../App";
import { EngineConsole } from "../console";
import { useLive } from "../live";
import { Badge, Empty, money, tidyTitle, useLoad, usePoll, When } from "../ui";
import { duration } from "./Worker";
import { Story } from "./Story";

const PARTS: { key: string; title: string; text: string; stat: (s: Row) => string }[] = [
  { key: "knowledge", title: "Knowledge", text: "Every claim with its trail, versions and status. Open one to see how we know it, or challenge it.",
    stat: (s) => `${s.claims} claims · ${s.flags} challenged` },
  { key: "skills", title: "Skills", text: "Skills written from claims, tested on cases written blind, published through a gate, rolled back if needed.",
    stat: (s) => `${s.skills_live} live` },
  { key: "memory", title: "Memory", text: "What happened when skills ran and what you said about it. Edit or delete anything it remembers.",
    stat: (s) => `${s.memories} this week` },
  { key: "wisdom", title: "Wisdom", text: "Reflections on what experience means, and principles tested before they are used everywhere.",
    stat: (s) => `${s.reflections} ${s.reflections === 1 ? "reflection" : "reflections"} this week` },
  { key: "encyclopedia", title: "Encyclopedia", text: "How the encyclopedia is built: rebuild it, edit the page types, and test how well Ask finds things.",
    stat: () => "" },
  { key: "graph", title: "Graph", text: "How claims, sources, skills, memories and decisions connect. Check what a change would touch.", stat: () => "" },
  { key: "status", title: "Status", text: "Usage limits, workers, notional cost and scheduled domain watches.", stat: (s) => `${money(s.cost)} in 7 days` },
];

export default function Engine({ ws }: PageProps) {
  const [role, setRole] = useState<string>("");
  const [sel, setSel] = useState<Row | null>(null);
  const agents = useLoad(() => api.get(`/agents${role ? `?role=${role}` : ""}`), [role]);
  const worker = useLoad(() => api.get("/worker"), []);
  const status = useLoad(() => api.get("/status"), []);
  const home = useLoad(() => api.get("/home"), []);
  const flags = useLoad(() => api.get<Row[]>("/flags"), []);
  const running = useLive();
  usePoll(agents.reload, running.length ? 5000 : 20000);
  usePoll(worker.reload, running.length ? 5000 : 20000);
  usePoll(status.reload, 30000);
  const a = agents.data;
  const [shown, setShown] = useState(20);
  const [allQueue, setAllQueue] = useState(false);
  const w = worker.data;
  const week = home.data?.week ?? {};
  const workers = w?.workers?.length ?? 0;
  const roles: Row[] = a?.roles ?? [];
  const current = roles.find((r) => r.role === role);
  const stats = { ...week, flags: flags.data?.length ?? 0, cost: status.data?.cost_7d,
    claims: home.data?.workspaces?.reduce((n: number, x: Row) => n + Number(x.claims ?? 0), 0) ?? week.claims };

  return (
    <div className="page engine">
      <header className="page-head">
        <div>
          <h1>Engine room</h1>
          <p>What every agent is doing and did, how your knowledge turns into skills that improve with use, and what it all runs on.</p>
        </div>
        <div className="engine-state small">
          <span><span className={`dot ${workers ? "good" : w ? "bad" : ""}`} />{workers ? `${workers} worker${workers > 1 ? "s" : ""} on` : w ? "No worker running" : "Checking workers"}</span>
          {w?.blocked_until ? <span className="warn-text">Rate limited until {new Date(w.blocked_until * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}</span>
            : <span className="muted">Within usage limits</span>}
          <span className="muted">{status.data ? `${money(status.data.cost_7d)} notional, 7 days` : "\u00a0"}</span>
          {status.data?.api && (status.data.api.configured
            ? <span className="muted" title={`Ask uses ${status.data.api.model}; key from ${status.data.api.source}`}>
                Claude API: {money(status.data.api.month_usd)} of {money(status.data.api.budget_usd)} this month</span>
            : <span className="warn-text" title={status.data.api.problem ?? "No key in ~/.config/intelligence/anthropic_api_key"}>
                Claude API not set up, so Ask uses the subscription</span>)}
        </div>
      </header>
      {!workers && w && <div className="notice warn">No worker is running, so queued work waits. Start one with <code>python -m intelligence worker</code>.</div>}

      <EngineConsole ws={ws.id} worker={w} status={status.data} />

      {w && w.queue?.length > 0 && (
        <section className="card up-next" aria-label="Up next">
          <h2>Up next <span className="muted small">{w.queue.length} waiting, taken in this order</span></h2>
          <ol>{w.queue.slice(0, allQueue ? undefined : 5).map((j: Row, i: number) => (
            <li key={j.id}><span className="pos">{i + 1}</span>
              <a className="grow" href={`#/${j.workspace_id}/studio/${j.id}`}>{tidyTitle(j.title)}</a>
              <span className="muted small">{i === 0 && j.eta_s < 10 ? "next" : `in about ${duration(j.eta_s)}`}</span></li>))}</ol>
          {w.queue.length > 5 && <button type="button" className="link-button small" aria-expanded={allQueue} onClick={() => setAllQueue(!allQueue)}>
            {allQueue ? "Show the first 5" : `Show all ${w.queue.length}`}</button>}
        </section>
      )}

      <section className="agents" aria-labelledby="agents-h">
        <div className="agents-head">
          <h2 id="agents-h">Agents</h2>
          <p className="muted small">{current ? current.what : `${a?.total ?? "…"} runs recorded. Every step of every run is kept, so you can replay it.`}</p>
        </div>
        <div className="role-tabs" role="tablist" aria-label="Agent roles">
          <button role="tab" aria-selected={!role} className={!role ? "on" : ""} onClick={() => { setRole(""); setSel(null); }}>
            All <span className="n">{a?.total ?? ""}</span></button>
          {roles.filter((r) => r.n > 0).map((r) => (
            <button key={r.role} role="tab" aria-selected={role === r.role} className={role === r.role ? "on" : ""}
              onClick={() => { setRole(r.role); setSel(null); }}>
              {running.some((j) => j.role === r.role) && <span className="live-dot sm" aria-label="running" />}
              {r.label} <span className="n">{r.n}</span></button>))}
        </div>
        <div className={`agents-body${sel ? " with-detail" : ""}`}>
          <ol className="runs" aria-label="Runs">
            {!a ? <li className="runs-loading"><Empty>{agents.error ?? "Loading…"}</Empty></li> : a.runs.slice(0, shown).map((r: Row) => {
              const live = !TERMINAL.has(r.status) && r.status !== "verifying" && r.status !== "queued";
              return (
                <li key={r.id}>
                  <button className={`run${sel?.id === r.id ? " on" : ""}`} aria-pressed={sel?.id === r.id} onClick={() => setSel(sel?.id === r.id ? null : r)}>
                    <span className="run-when small muted">{r.started_at ? <When at={r.started_at} /> : "queued"}</span>
                    <span className={`run-role is-${r.role}`}>{live && <span className="live-dot sm" aria-hidden="true" />}{r.agent}</span>
                    <span className="run-title"><span className="run-title-t">{tidyTitle(r.title.replace(/^(Ask|Article|Banner|Verify|Re-check):\s*/, ""))}</span></span>
                    <span className="run-result small">{r.status === "failed" ? <Badge tone="bad">failed</Badge> : live ? <Badge tone="info">running</Badge> : null} <span className="rt">{r.result}</span></span>
                    <span className="run-dur small muted mono">{r.took_s != null ? duration(r.took_s) : ""}</span>
                  </button>
                </li>
              );
            })}
            {a?.runs.length === 0 && <li><Empty>No runs for this role yet.</Empty></li>}
            {a && a.runs.length > shown && <li><button className="runs-more" onClick={() => setShown(shown + 30)}>Show {Math.min(30, a.runs.length - shown)} older runs</button></li>}
          </ol>
          {sel && (
            <aside className="run-detail" aria-label="Run detail">
              <div className="row"><b className="grow">{sel.agent}</b>
                <button className="ghost small" onClick={() => setSel(null)} aria-label="Close run detail">Close</button></div>
              <h3>{sel.title}</h3>
              <p className="small muted"><When at={sel.started_at ?? sel.created_at} />
                {sel.took_s != null && ` · took ${duration(sel.took_s)}`} · {money(sel.notional_cost_usd)}</p>
              {sel.result && <p className="small"><b>Result:</b> {sel.result}</p>}
              <Story key={sel.id} job={sel} />
              <a className="button small" href={`#/${sel.workspace_id}/${sel.kind === "ask" && sel.thread_id ? `ask/${sel.thread_id}` : `studio/${sel.id}`}`}>
                {sel.kind === "ask" && sel.thread_id ? "Open the conversation" : "Open the run"}</a>
            </aside>
          )}
        </div>
      </section>

      <section className="card loop-card" aria-labelledby="loop-h">
        <div className="card-head"><h2 id="loop-h">The learning loop</h2><span className="muted small">This week. Every stage proposes; you decide at each gate.</span></div>
        <ol className="loop-steps">
          {[["Research", `${week.research ?? 0} runs`, "studio"], ["Knowledge", `${week.claims ?? 0} new claims`, "knowledge"],
            ["Skills", `${week.skills_live ?? 0} live`, "skills"], ["Memory", `${week.memories ?? 0} experiences`, "memory"],
            ["Wisdom", `${week.reflections ?? 0} ${week.reflections === 1 ? "reflection" : "reflections"}`, "wisdom"]].map(([t, v, k], i) => (
            <li key={k}><a href={`#/${ws.id}/${k}`}><span className="loop-n mono">{i + 1}</span><span className="muted small">{t}</span><b>{v}</b></a></li>))}
        </ol>
      </section>

      <section aria-labelledby="parts-h">
        <h2 id="parts-h" className="parts-h">The parts, and when you'd open them</h2>
        <div className="parts">
          {PARTS.map((p) => (
            <a key={p.key} className="card part" href={`#/${ws.id}/${p.key}`}>
              <h3>{p.title}</h3><p className="muted">{p.text}</p>
              {p.stat(stats) && <span className="small part-stat">{p.stat(stats)}</span>}
            </a>))}
        </div>
      </section>
    </div>
  );
}
