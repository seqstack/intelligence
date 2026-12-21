import { Fragment, useEffect, useMemo, useRef, useState } from "react";
import { api, type Row } from "../api";
import { go, type PageProps } from "../App";
import { Badge, DecisionForm, Empty, Markdown, Modal, PageHead, Section, toast, useAction, useLoad, usePoll, useTitle, When } from "../ui";
import { Decision } from "../skill/Decision";
import { RetireButton, SkillCard, Star } from "../skill/Library";
import "../skill/skill.css";
import { caseKind, caseName, chips, foundation, modelName, splitSteps, type Step } from "../skill/foundation";
import { Decisions } from "./Knowledge";
import { EvalSummary, Feedback } from "./Studio";

export default function Skills({ ws, id, reloadWs }: PageProps) {
  return id ? <SkillPage key={id} id={id} ws={ws} reloadWs={reloadWs} /> : <SkillList key={ws.id} ws={ws} />;
}

function SkillList({ ws }: { ws: Row }) {
  const [q, setQ] = useState("");
  const term = useDebounced(q.trim(), 200);
  const list = useLoad(() => api.get<Row>(`/skills?${new URLSearchParams({ ws: ws.id, ...(term ? { q: term } : {}) })}`), [ws.id, term]);
  usePoll(list.reload, 15000);
  const [authoring, setAuthoring] = useState(false);
  const { run, busy } = useAction();
  const all: Row[] = list.data?.skills ?? [];
  const live = all.filter((s) => s.state === "live");
  const groups: [string, string, Row[], boolean][] = term ? [["results", `${all.length} ${all.length === 1 ? "skill" : "skills"} found`, all, true]] : [
    ["fav", "Your favourites", live.filter((s) => s.favorite), true],
    ["ready", live.some((s) => s.favorite) ? "Everything else, most used first" : "Ready to use, most used first", live.filter((s) => !s.favorite && !s.dormant), true],
    ["testing", "In their test", all.filter((s) => s.state === "testing" || s.state === "waiting"), true],
    ["dormant", "Dormant: no star and no run for three months", live.filter((s) => s.dormant && !s.favorite), false],
    ["failed", "Didn't pass their test", all.filter((s) => s.state === "failed"), false],
    ["retired", "Retired", all.filter((s) => s.state === "retired"), false],
  ];
  const writing: Row[] = (list.data?.writing ?? []);
  return (
    <div className="page narrow">
      <PageHead title="Skills" sub="Claude writes them from your wiki pages and tests each one before it is used. Star the ones you use: stars and use put a skill first, and skills nobody uses fade out."
        actions={<button className="primary" onClick={() => setAuthoring(true)}>Write a new skill</button>} />
      <div className="lib-search">
        <input type="search" aria-label="Search skills" placeholder="Search skills" value={q} onChange={(e) => setQ(e.target.value)} />
      </div>
      {writing.length > 0 && !term && (
        <ul className="lib-writing">{writing.map((j) => (
          <li key={j.id}><span className="pulse" /> <a href={`#/${j.workspace_id}/studio/${j.id}`}>{j.title}</a>{j.status === "queued" && <span className="muted"> · {j.status_reason?.startsWith("waiting for its facts") ? "waiting for its facts to be checked" : "waiting its turn"}</span>}</li>))}</ul>)}
      {!list.data ? <Empty>{list.error ?? "Loading…"}</Empty> : all.length === 0
        ? <div className="card"><Empty>{term ? `No skill matches “${term}”.` : `There are no skills yet. They are written from wiki pages with enough claims while nothing else runs, or now from any page's “Write a skill from this page”.`}</Empty></div>
        : groups.filter(([, , rows]) => rows.length > 0).map(([key, title, rows, open]) => open ? (
          <section key={key} className="lib-group"><h2>{title}</h2>
            <ul className="sk-list lib-list">{rows.map((s) => <SkillCard key={s.id} s={s} onChanged={list.reload} />)}</ul></section>
        ) : (
          <details key={key} className="lib-group"><summary><h2>{title} <span className="muted">({rows.length})</span></h2></summary>
            <ul className="sk-list lib-list">{rows.map((s) => <SkillCard key={s.id} s={s} onChanged={list.reload} />)}</ul></details>))}
      {list.data && (
        <label className="lib-auto small"><input type="checkbox" checked={list.data.auto} disabled={busy} onChange={(e) =>
          run(() => api.patch(`/workspaces/${ws.id}/config`, { config: { auto_skills: e.target.checked } }),
            e.target.checked ? "Skills are written and tested by themselves" : "New skill versions wait for your decision").then(list.reload)} />
          {" "}Write skills from wiki pages and let their tests decide. Off: every new version waits for your decision.</label>)}
      {list.data && <p className="lib-auto small muted">Your own apps can find and use every skill in use at <a href="/api/v1/skills" target="_blank" rel="noreferrer"><code>{window.location.origin}/api/v1/skills</code></a>. Each skill's “Use from your apps” shows how.</p>}
      {authoring && <AuthorModal ws={ws} onClose={() => setAuthoring(false)} />}
    </div>
  );
}

function useDebounced<T>(value: T, ms: number): T {
  const [v, setV] = useState(value);
  useEffect(() => { const t = setTimeout(() => setV(value), ms); return () => clearTimeout(t); }, [value, ms]);
  return v;
}

function AuthorModal({ ws, onClose }: { ws: Row; onClose: () => void }) {
  const [request, setRequest] = useState("");
  const { run, busy } = useAction();
  return (
    <Modal title="Write a new skill" onClose={onClose}>
      <p className="small muted">Describe something you want done the same way every time. An agent writes the steps,
        grounded in your encyclopedia, with its own test cases; a second agent writes more tests without seeing the steps.
        The skill is used once it passes them and does at least as well as Claude without it. To turn a conversation
        into a skill, use “Make a skill” in Ask.</p>
      <textarea rows={4} placeholder="What should the skill do? e.g. Plan the replicates and sequencing depth for a bulk RNA-seq experiment"
        value={request} onChange={(e) => setRequest(e.target.value)} />
      <button className="primary" disabled={busy || request.trim().length < 5} onClick={async () => {
        const r = await run(() => api.post(`/workspaces/${ws.id}/skills/author`, { request }), "An agent is writing the skill");
        if (r) { onClose(); go({ section: "studio", id: r.id }); }
      }}>Start writing</button>
    </Modal>
  );
}

const PARTS = {
  instructions: "Instructions", versions: "Versions", cases: "Tests", evals: "Test results", runs: "Past runs", history: "History",
} as const;
type Part = keyof typeof PARTS;

function SkillPage({ id, ws, reloadWs }: { id: string; ws: Row; reloadWs: () => void }) {
  const s = useLoad(() => api.get(`/skills/${id}`), [id]);
  const q = useLoad(() => api.get<Row | null>(`/skills/${id}/decision`), [id]);
  // Chosen once, when both have loaded: a proposal that arrives while you type must not replace the page under you.
  const [main, setMain] = useState<"decide" | "run" | null>(null);
  const [part, setPart] = useState<Part | null>(null);
  const [said, setSaid] = useState("");
  const d = s.data, dec = q.data, ready = !!d && q.data !== undefined;
  const testing = ["queued", "running", "paused", "cancel_requested"].includes(dec?.test.state);
  usePoll(s.reload, 15000);
  usePoll(q.reload, testing ? 3000 : 15000);
  useEffect(() => { if (ready && !main) setMain(dec && (dec.waiting || !d.active_version_id) ? "decide" : "run"); }, [ready, main, dec, d]);
  useTitle([d?.name]);
  const reload = () => { s.reload(); q.reload(); reloadWs(); };
  if (!d || !ready || !main) return <div className="page sk"><Empty>{s.error ?? q.error ?? "Loading…"}</Empty></div>;
  const active = d.versions.find((v: Row) => v.id === d.active_version_id);
  const view = main === "decide" && dec ? "decide" : "run";
  const show = (m: "decide" | "run") => { setPart(null); setMain(m); setSaid(""); window.scrollTo({ top: 0 }); };
  return (
    <div className="page sk">
      <div className="sk-crumb">
        <nav aria-label="Where you are"><a href={`#/${ws.id}/skills`}>Skills</a>
          {(part || view === "decide") && <><span aria-hidden="true">/</span>{part
            ? <button className="link-button" onClick={() => setPart(null)}>{d.name}</button> : <span className="here">{d.name}</span>}</>}</nav>
        <DetailsMenu d={d} active={active} dec={dec} view={part ?? view} onPart={(p) => { setPart(p); setSaid(""); window.scrollTo({ top: 0 }); }} onMain={show} />
      </div>
      {part ? <>
        <header className="sk-head"><h1>{PARTS[part]}</h1></header>
        <div className="card sk-part">
          {part === "instructions" && ((v) => v ? <><p className="muted small">Version {v.version}, {v === active ? "in use" : "proposed"}</p><VersionBody v={{ ...v, workspace_id: d.workspace_id }} /></> : <Empty>No version yet.</Empty>)(active ?? d.versions[0])}
          {part === "versions" && <Versions d={d} reload={reload} decides={dec?.version.id} onDecide={() => show("decide")} />}
          {part === "cases" && <Cases d={d} reload={reload} />}
          {part === "evals" && <Evals d={d} />}
          {part === "runs" && <Executions d={d} />}
          {part === "history" && <>
            <Section level="h2" title="Decisions"><Decisions rows={d.decisions} /></Section>
            <Section level="h2" title="Reflections">
              {d.reflections.length ? <ul>{d.reflections.map((r: Row) => (
                <li key={r.id}><a href={`#/${d.workspace_id}/wisdom/${r.id}`}>{r.recommended_action.replace(/_/g, " ")}</a> <Badge>{r.status}</Badge> <When at={r.created_at} />
                  <div className="small">{r.assessment}</div></li>))}</ul> : <Empty>No reflections yet.</Empty>}
            </Section></>}
        </div></>
        : view === "decide" ? <Decision key={dec!.version.id} d={dec!} skill={d} reload={reload} onDecided={(t) => { setSaid(t); setMain("run"); reload(); window.scrollTo({ top: 0 }); }} />
        : <Use d={d} active={active} dec={dec ?? null} said={said} onSaid={setSaid} reload={reload} onDecide={() => show("decide")} onRuns={() => setPart("runs")}
            onPart={(p) => { setPart(p); setSaid(""); window.scrollTo({ top: 0 }); }} />}
    </div>
  );
}

/** Everything that is not needed to decide or to run the skill. */
function DetailsMenu({ d, active, dec, view, onPart, onMain }: {
  d: Row; active?: Row; dec?: Row | null; view: string; onPart: (p: Part) => void; onMain: (m: "decide" | "run") => void }) {
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null), button = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (!open) return;
    const out = (e: PointerEvent) => { if (!root.current?.contains(e.target as Node)) setOpen(false); };
    document.addEventListener("pointerdown", out);
    return () => document.removeEventListener("pointerdown", out);
  }, [open]);
  const must = d.cases.filter((c: Row) => c.critical).length;
  const about: Record<Part, string> = {
    instructions: "What the skill tells Claude to do",
    versions: [active && `${active.version} in use`, dec && `${dec.version.version} proposed`].filter(Boolean).join(", ") || `${d.versions.length}`,
    cases: `${d.cases.length}${must ? `, of which ${must} must pass` : ""}`,
    evals: `${d.eval_runs.length} ${d.eval_runs.length === 1 ? "test run" : "test runs"}, with every report`,
    runs: `${d.executions.length} ${d.executions.length === 1 ? "run" : "runs"}`, history: "Every decision and its reason",
  };
  const item = (key: string, title: string, text: string, f: () => void) => (
    <li key={key}><button aria-current={view === key ? "page" : undefined} onClick={() => { setOpen(false); button.current?.focus(); f(); }}><b>{title}</b><span>{text}</span></button></li>);
  return (
    <div className="sk-details" ref={root} onKeyDown={(e) => { if (e.key === "Escape" && open) { setOpen(false); button.current?.focus(); } }}
      onBlur={(e) => { if (e.relatedTarget && !root.current?.contains(e.relatedTarget as Node)) setOpen(false); }}>
      <button ref={button} className="link-button" aria-expanded={open} onClick={() => setOpen(!open)}>Details
        <svg aria-hidden="true" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="m6 9 6 6 6-6" /></svg></button>
      {open && <ul>
        {dec && view !== "decide" && item("decide", "Decide", active ? `Replace version ${active.version} with version ${dec.version.version}?` : "Start using this skill?", () => onMain("decide"))}
        {view !== "run" && item("run", "The skill", "What it does, its steps and the facts it rests on", () => onMain("run"))}
        {(Object.keys(PARTS) as Part[]).map((p) => item(p, PARTS[p], about[p], () => onPart(p)))}</ul>}
    </div>
  );
}

/** The skill as a document: what it does and how well it did in its test, when to use it, what goes in and out,
 * its steps standing on the facts they rest on, its tests, and how your apps use it. */
function Use({ d, active, dec, said, onSaid, reload, onDecide, onRuns, onPart }: {
  d: Row; active?: Row; dec: Row | null; said: string; onSaid: (t: string) => void; reload: () => void; onDecide: () => void; onRuns: () => void; onPart: (p: Part) => void }) {
  const [editing, setEditing] = useState(false);
  const [modal, setModal] = useState<"run" | "ask" | "use" | "apps" | null>(null);
  const { run, busy } = useAction();
  const shown: Row | undefined = active ?? d.versions[0];
  const newest: Row | undefined = d.versions[0];
  // The newest version, if its test set it aside: the owner may still use it.
  const aside = newest && newest.status === "rejected" && (!active || newest.version > active.version) ? newest : null;
  const deps: Row[] = (shown?.dependencies ?? []).filter((x: Row) => x.claim_version_id);
  const stale = deps.filter((x) => x.latest_version !== x.version);
  const changing: Row[] = d.changing ?? [];
  const last = d.last_run;
  const ws = d.workspace_id;
  const state = d.retired_at ? ["Retired", "muted"] : shown === active ? [`In use · version ${shown?.version}`, "good"]
    : shown ? [`Version ${shown.version} · ${shown.status === "rejected" ? "set aside" : "not in use yet"}`, "warn"] : null;
  return (
    <>
      <header className="sk-hero">
        <div className="sk-hero-main">
          <div className="sk-chips">
            {state && <span className={`sk-chip ${state[1]}`}>{state[0]}</span>}
            {d.threads?.length > 0 ? <span className="sk-chip">Made <When at={d.created_at} /> from a conversation</span>
              : <span className="sk-chip">Made <When at={d.created_at} /></span>}
          </div>
          <div className="sk-title"><h1>{d.name}</h1><Star s={d} size={22} onChange={reload} /></div>
          <p className="sk-lede">{shown?.description ?? ""}</p>
          {(d.threads?.length > 0 || d.pages?.length > 0) && <p className="sk-pages">
            {d.threads?.length > 0 && <>Made from the conversation {d.threads.map((t: Row, i: number) => <Fragment key={t.id}>{i > 0 && ", "}<a href={`#/${t.workspace_id ?? ws}/ask/${t.id}`}>{t.title}</a></Fragment>)}</>}
            {d.threads?.length > 0 && d.pages?.length > 0 && " · "}
            {d.pages?.length > 0 && <>facts from {d.pages.slice(0, 3).map((p: Row, i: number) => <Fragment key={p.id}>{i > 0 && (i === Math.min(d.pages.length, 3) - 1 && d.pages.length <= 3 ? " and " : ", ")}<a href={`#/${ws}/wiki/${p.id}`}>{p.title}</a></Fragment>)}{d.pages.length > 3 && ` and ${d.pages.length - 3} more ${d.pages.length - 3 === 1 ? "page" : "pages"}`}</>}
          </p>}
          {!editing && shown && <div className="sk-actions">
            {active && !d.retired_at && <button className="primary" onClick={() => setModal("run")}>Run it</button>}
            {!d.retired_at && <button onClick={() => setModal("ask")}>Ask Claude to change it</button>}
            {!d.retired_at && <button onClick={() => setEditing(true)}>Edit</button>}
            {active && !d.retired_at && <button onClick={() => setModal("apps")}>Use from your apps</button>}
            <a className="button ghost" href={`/api/skill-versions/${shown.id}/export`} target="_blank" rel="noreferrer">SKILL.md</a>
          </div>}
        </div>
        <Proof d={d} v={shown} onPart={onPart} />
      </header>
      {said && <p className="sk-said" role="status">{said}</p>}
      {d.retired_at && <div className="sk-waits"><span>Retired <When at={d.retired_at} />{d.retired_reason ? `: ${d.retired_reason}` : "."} It isn't offered on pages or in the list.</span><RetireButton s={d} onDone={reload} /></div>}
      {changing.map((j) => (
        <div key={j.id} className="sk-waits"><span><span className="pulse" /> {j.owner_change ? <>Claude is changing it: “{j.owner_change}”</> : "Claude is rewriting it"}
          {j.status === "queued" && <span className="muted"> · waiting its turn</span>}. The new version is tested before it is used.</span>
          <a className="button" href={`#/${ws}/studio/${j.id}`}>Watch</a></div>))}
      {dec && !d.retired_at && (dec.auto
        ? <div className="sk-waits"><span>Version {dec.version.version} {["queued", "running", "paused"].includes(dec.test.state) ? "is in its test" : "waits for its test"}. {active ? `It replaces version ${active.version} if it does at least as well.` : "It is used once it passes."}</span><button onClick={onDecide}>See the test</button></div>
        : <div className="sk-waits"><span>Version {dec.version.version} is proposed and waits for your decision.</span><button onClick={onDecide}>Decide</button></div>)}
      {aside && !dec && !d.retired_at && (
        <div className="sk-waits aside"><span>Version {aside.version} didn't pass its test{active ? `, so version ${active.version} stays in use` : ""}.</span>
          <span className="row"><button onClick={() => onPart("evals")}>See why</button><button onClick={() => setModal("use")}>Use it anyway</button></span></div>)}
      {stale.length > 0 && <p className="banner warn">{stale.length} {stale.length === 1 ? "fact" : "facts"} this skill rests on changed since this version was written. They are marked below.</p>}

      {!shown ? <div className="card"><Empty>This skill has no version yet.</Empty></div>
        : editing ? <EditSkill d={d} v={shown} active={active} onCancel={() => setEditing(false)} onSaved={(t) => { setEditing(false); onSaid(t); reload(); window.scrollTo({ top: 0 }); }} />
        : <>
          <section className="sk-when" aria-label="When to use it">
            <div><h2><svg aria-hidden="true" width="18" height="18" viewBox="0 0 18 18"><circle cx="9" cy="9" r="8" className="yes" /><path d="M5.6 9.3l2.2 2.2 4.6-4.9" /></svg>Use it for</h2><Markdown text={shown.applicability || "Not stated."} /></div>
            <div><h2><svg aria-hidden="true" width="18" height="18" viewBox="0 0 18 18"><circle cx="9" cy="9" r="8" className="no" /><path d="M6.2 6.2l5.6 5.6M11.8 6.2l-5.6 5.6" /></svg>Not for</h2><Markdown text={shown.exclusions || "Not stated."} /></div>
          </section>
          <section className="sk-io" aria-label="What goes in and what comes out">
            <div><h2>You give it</h2><Chips md={shown.inputs} /></div>
            <svg className="sk-io-arrow" aria-hidden="true" width="56" height="24" viewBox="0 0 56 24"><path d="M3 12h46M42 5l7 7-7 7" /></svg>
            <div><h2>You get</h2><Chips md={shown.outputs} out /></div>
          </section>
          <Steps v={shown} deps={deps} ws={ws} />
          <Tests d={d} v={shown} onPart={onPart} />
          {((shown.motivated_by?.rules ?? []).length > 0 || (shown.motivated_by?.unconfirmed ?? []).length > 0) && <section className="sk-notes" aria-label="Notes behind the skill">
            {(shown.motivated_by?.rules ?? []).length > 0 && <div><h2>Your own rules</h2>
              <p className="sk-doc-note">From the conversation. No source can check these, so the skill follows them as you said them.</p>
              <ul className="sk-rules">{shown.motivated_by.rules.map((u: string) => <li key={u}>{u}</li>)}</ul></div>}
            {(shown.motivated_by?.unconfirmed ?? []).length > 0 && <div><h2>Said in the conversation, not confirmed</h2>
              <p className="sk-doc-note">No source backed these, so they are not in your wiki and the skill doesn't rely on them.</p>
              <ul className="sk-unsure">{shown.motivated_by.unconfirmed.map((u: string) => <li key={u}>{u}</li>)}</ul></div>}
          </section>}
          {active && !d.retired_at && <section className="sk-band" aria-labelledby="sk-apps-h">
            <div><h2 id="sk-apps-h">Use it from your apps</h2><p>Your apps fetch the skill and its facts as they stand now, so a fact that changes in your wiki reaches every app that uses it.</p>
              <button onClick={() => setModal("apps")}>Show how</button></div>
            <pre>{`GET  /api/v1/skills/${d.slug}\nGET  /api/v1/skills/${d.slug}/facts\nPOST /api/v1/skills/${d.slug}/run\nPOST /api/v1/skills/${d.slug}/used`}</pre>
          </section>}
          <p className="sk-doc-foot">Version {shown.version}{shown === active ? ", in use" : `, ${shown.status === "candidate" ? "proposed" : shown.status === "rejected" ? "set aside" : shown.status}`} · written <When at={shown.created_at} />
            {shown.permitted_tools?.length > 0 && <> · may use {shown.permitted_tools.join(", ")}</>}</p>
        </>}

      <div className="sk-foot">
        <section><h2>Last run</h2>
          {last ? <button className="sk-last" onClick={onRuns}><span><b>{last.title}</b><span>{last.result}</span></span><When at={last.at} /></button> : <p>It has not been used yet.</p>}</section>
        {active && <section><h2>Better next time</h2>
          <p>An agent reads its past runs and proposes a new version, which is tested like any other.</p>
          <button className="link-button" disabled={busy} onClick={async () => {
            const r = await run(() => api.post(`/skills/${d.id}/reflect`, { trigger: "manual review" }), "An agent is looking at past runs");
            if (r) { reload(); go({ section: "studio", id: r.id }); }
          }}>Look for improvements</button></section>}
        {!d.retired_at && d.active_version_id && <section><h2>Not useful?</h2>
          <p>Skills you never star or run fade out by themselves. Retire it to stop it being offered now.</p>
          <RetireButton s={d} onDone={reload} /></section>}
      </div>
      {modal === "run" && active && <RunModal d={d} active={active} onClose={() => setModal(null)} />}
      {modal === "apps" && active && <AppsModal d={d} active={active} onClose={() => setModal(null)} />}
      {modal === "ask" && <AskChange d={d} onClose={() => setModal(null)} onDone={(t) => { setModal(null); onSaid(t); reload(); }} />}
      {modal === "use" && aside && <UseAnyway d={d} v={aside} active={active} onClose={() => setModal(null)} onDone={(t) => { setModal(null); onSaid(t); reload(); }} />}
    </>
  );
}

/** The newest finished test of this version: its scores against Claude alone (or the version before). */
function testOf(d: Row, v?: Row): Row | null {
  if (!v) return null;
  const runs = [...(d.eval_runs ?? [])].filter((e: Row) => e.status === "completed" && e.summary?.variants?.candidate
    && (e.variants ?? []).some((x: Row) => x.key === "candidate" && x.skill_version_id === v.id))
    .sort((a: Row, b: Row) => String(b.created_at).localeCompare(String(a.created_at)));
  return runs[0] ?? null;
}

function Proof({ d, v, onPart }: { d: Row; v?: Row; onPart: (p: Part) => void }) {
  const e = testOf(d, v);
  const p = v && v.id === d.active_version_id ? d.proof : null;
  const s = e?.summary;
  const per: Row[] = s?.per_case ?? [];
  const cases = p?.cases ?? per.length, passed = p?.passed ?? per.filter((c) => c.candidate).length;
  const before = p?.before ?? per.filter((c) => c.baseline).length;
  const base = s?.variants?.baseline, cand = s?.variants?.candidate;
  const baseLabel = base?.label && base.label !== "no skill" ? base.label.replace(/^v(\d+).*/, "Version $1") : "Claude alone";
  if (!cases) return (
    <aside className="sk-proof empty" aria-label="Test result"><span className="sk-proof-meta">Not tested yet</span>
      <p>It is used once it passes its test and does at least as well as Claude without it.</p></aside>);
  const bar = (label: string, score: number | undefined, mine: boolean) => score == null ? null : (
    <div className={`sk-bar${mine ? " mine" : ""}`}><div><span>{label}</span><span className="num">{score.toFixed(2)}</span></div><i><b style={{ width: `${Math.round(score * 100)}%` }} /></i></div>);
  return (
    <aside className="sk-proof" aria-label="Test result">
      <span className="sk-proof-meta">Tested {e && <When at={e.finished_at ?? e.created_at} />}{e?.model && <> · {modelName(e.model)}</>}</span>
      <div className="sk-proof-big"><b>{passed}<span>/{cases}</span></b><span>tests passed<br />with the skill</span></div>
      {bar("With the skill", cand?.mean_score, true)}
      {bar(baseLabel, base?.mean_score, false)}
      <p>{cand ? "Average score per test. " : ""}{baseLabel} passed {before} of {cases}.</p>
      <button className="link-button" onClick={() => onPart("evals")}>See every report</button>
    </aside>
  );
}

/** A short markdown list as chips; anything else as markdown. */
function Chips({ md, out }: { md?: string; out?: boolean }) {
  const c = chips(md ?? "");
  if (!c) return <Markdown text={md || "Not stated."} />;
  const lead = c.rest.filter((r) => r.endsWith(":") && !/^required\s*:$/i.test(r));
  const more = c.rest.filter((r) => !r.endsWith(":"));
  const Tag = out ? "ol" : "ul";
  return (<>
    {lead.map((r) => <p key={r} className="sk-io-lead">{r.replace(/:$/, "")}</p>)}
    <Tag className={`sk-chiplist${out ? " out" : ""}`}>{c.items.map((t, i) => <li key={i}>{out && <span className="num">{i + 1}</span>}{t}</li>)}</Tag>
    {more.map((r) => <p key={r} className="sk-io-more">{r}</p>)}
  </>);
}

/** The signature of the page: the steps on the left, and on the right the facts the chosen step rests on, lit up
 * among all the facts of the skill. */
function Steps({ v, deps, ws }: { v: Row; deps: Row[]; ws: string }) {
  const { preamble, steps } = useMemo(() => splitSteps(v.instructions ?? ""), [v.instructions]);
  const f = useMemo(() => foundation(steps, deps), [steps, deps]);
  const biggest = steps.reduce<Step | null>((b, s) => (f.byStep.get(s.key)!.length > (b ? f.byStep.get(b.key)!.length : 0) ? s : b), null);
  const [sel, setSel] = useState<string | null>(() => biggest?.key ?? steps[0]?.key ?? null);
  const [all, setAll] = useState(false);
  const [more, setMore] = useState(false);
  const numbered = steps.filter((s) => s.n != null).length;
  const rules: string[] = v.motivated_by?.rules ?? [];
  if (!steps.length) return (
    <section className="sk-steps" aria-labelledby="sk-steps-h"><h2 id="sk-steps-h" className="sk-h">Steps</h2>
      <div className="card sk-plain"><Markdown text={v.instructions || "Not stated."} /></div>
      {deps.length > 0 && <div className="card sk-plain"><h3>The facts it rests on</h3><ul className="sk-facts">{deps.map((x) => <Fact key={x.claim_version_id} x={x} ws={ws} />)}</ul></div>}
    </section>);
  const cur = all ? null : steps.find((s) => s.key === sel) ?? null;
  const lit = new Set((cur ? f.byStep.get(cur.key)! : all ? deps : []).map((x) => x.claim_version_id));
  const count = (s: Step) => f.byStep.get(s.key)!.length;
  const conf = (c?: string) => (c === "high" || c === "medium" || c === "low" ? c : "none");
  const tally = (c: string) => deps.filter((x) => conf(x.confidence) === c).length;
  const changed = deps.filter((x) => x.latest_version !== x.version).length;
  const listed = cur ? f.byStep.get(cur.key)! : all ? deps : [];
  const panel = (short: boolean) => (
    <div className="sk-found">
      <div className="sk-found-head">
        <div><span>{cur ? (cur.n != null ? `Under step ${cur.n}` : `Under ${cur.title}`) : "The whole skill"}</span>
          <b>{cur ? (count(cur) ? `${count(cur)} of ${deps.length} facts` : "No facts cited here") : `All ${deps.length} facts`}</b></div>
        {deps.length > 0 && <button className="small" aria-pressed={all} onClick={() => setAll(!all)}>{all ? "Back to the step" : `All ${deps.length}`}</button>}
      </div>
      {deps.length > 0 && <div className="sk-tiles" aria-hidden="true">{f.order.map(({ fact, step }, i) => (
        <i key={fact.claim_version_id} title={fact.latest_statement ?? fact.statement} style={{ transitionDelay: `${(i % 17) * 8}ms` }}
          className={`c-${conf(fact.confidence)}${lit.has(fact.claim_version_id) ? " on" : ""}${fact.latest_version !== fact.version ? " changed" : ""}`}
          onClick={() => { if (step) { setAll(false); setSel(step); } }} />))}</div>}
      {deps.length > 0 && <div className="sk-legend">
        {tally("high") > 0 && <span><i className="c-high on" />High confidence · {tally("high")}</span>}
        {tally("medium") > 0 && <span><i className="c-medium on" />Medium · {tally("medium")}</span>}
        {tally("low") > 0 && <span><i className="c-low on" />Low · {tally("low")}</span>}
        <span>{changed ? <><i className="changed on c-none" />Changed since written · {changed}</> : "None changed since written"}</span>
      </div>}
      {listed.length > 0 && <ul className="sk-facts">{(short && !more ? listed.slice(0, 3) : listed).map((x) => <Fact key={x.claim_version_id} x={x} ws={ws} />)}</ul>}
      {short && !more && listed.length > 3 && <button className="link-button" onClick={() => setMore(true)}>Show all {listed.length}</button>}
      {cur && !listed.length && <p className="sk-doc-note">This step cites none of the facts.</p>}
      {cur && !listed.length && rules.length > 0 && <div className="sk-found-rule"><span>Your own rules apply to the whole skill:</span><ul>{rules.map((r) => <li key={r}>{r}</li>)}</ul></div>}
    </div>);
  return (
    <section className="sk-steps" aria-labelledby="sk-steps-h">
      <div className="sk-steps-head">
        <h2 id="sk-steps-h" className="sk-h">{numbered ? `${numbered} ${numbered === 1 ? "step" : "steps"}` : "Its steps"}{deps.length ? `, standing on ${deps.length} checked ${deps.length === 1 ? "fact" : "facts"}` : ""}</h2>
        <p>{deps.length ? "Open a step to read it and see the facts under it. Each fact is a claim in your wiki, read as it stands today." : "Open a step to read it."}</p>
        {deps.length > 0 && <p className="sk-steps-hint">The link between steps and facts is found from the authors and tools each step cites.</p>}
      </div>
      {preamble && <div className="sk-pre"><Markdown text={preamble} /></div>}
      <div className="sk-steps-grid">
        <ol className="sk-steplist">{steps.map((s) => {
          const on = !all && s.key === sel;
          return (
            <li key={s.key} className={on ? "on" : undefined}>
              <button aria-expanded={on} onClick={() => { setAll(false); setMore(false); setSel(on ? null : s.key); }}>
                <span className="sk-num">{s.n ?? <i />}</span>
                <span className="sk-step-t"><b>{s.title}{s.note && <span> · {s.note}</span>}</b>{!on && s.gist && <span>{s.gist}</span>}</span>
                <span className="sk-step-c">{count(s) ? `${count(s)} ${count(s) === 1 ? "fact" : "facts"}` : ""}</span>
              </button>
              {on && <div className="sk-step-body"><Markdown text={s.body} /><div className="sk-found-inline">{panel(true)}</div></div>}
            </li>);
        })}</ol>
        <aside className="sk-found-side" aria-label="The facts under the chosen step">{panel(false)}</aside>
      </div>
    </section>
  );
}

/** Every test case, with whether the skill and Claude without it passed it in the newest test. */
function Tests({ d, v, onPart }: { d: Row; v: Row; onPart: (p: Part) => void }) {
  const e = testOf(d, v);
  const res = new Map<string, Row>((e?.summary?.per_case ?? []).map((c: Row) => [c.case_id, c]));
  const cases: Row[] = [...d.cases].sort((a, b) => Number(b.critical) - Number(a.critical));
  if (!cases.length) return null;
  const alone = e?.summary?.variants?.baseline?.label && e.summary.variants.baseline.label !== "no skill" ? "The version before" : "Claude alone";
  return (
    <section className="sk-tests" aria-labelledby="sk-tests-h">
      <div className="sk-steps-head"><h2 id="sk-tests-h" className="sk-h">How it was tested</h2>
        <p>Each test runs with the skill and with {alone === "Claude alone" ? "Claude alone" : "the version before"}. Must-pass tests decide whether a version goes into use.</p></div>
      <ul className="sk-cases">{cases.map((c) => {
        const r = res.get(c.id);
        return (
          <li key={c.id}>
            <div className="sk-case-tags"><span>{caseKind(c.kind)}</span>{c.critical && <span className="must">Must pass</span>}{c.source === "independent" && <span title="Written by a second agent that never saw the steps">Independent</span>}</div>
            <h3>{caseName(c.name)}</h3>
            {r ? <p className="sk-case-r"><span className={r.candidate ? "good-text" : "bad-text"}>Skill {r.candidate ? "passed" : "failed"}</span><span>{alone} {r.baseline ? "passed" : "failed"}</span></p>
              : <p className="sk-case-r"><span>Not in the newest test</span></p>}
          </li>);
      })}</ul>
      <div className="row"><button className="link-button" onClick={() => onPart("cases")}>See and add tests</button><button className="link-button" onClick={() => onPart("evals")}>Read the test reports</button></div>
    </section>
  );
}

/** One fact the skill rests on, as it stands now. */
function Fact({ x, ws }: { x: Row; ws: string }) {
  const changed = x.latest_version !== x.version;
  const gone = ["superseded", "withdrawn"].includes(x.latest_status);
  const conf = x.confidence ? `${x.confidence[0].toUpperCase()}${x.confidence.slice(1)} confidence` : null;
  return (
    <li className={gone ? "gone" : undefined}>
      <a href={`#/${x.workspace_id ?? ws}/knowledge/${x.claim_id}`}>{x.latest_statement ?? x.statement}</a>
      <span className="sk-fact-meta">
        {conf && <span className={`conf ${x.confidence}`}>{conf}</span>}
        {x.sources != null && <span>{x.sources} {x.sources === 1 ? "source" : "sources"}</span>}
        {x.latest_status === "provisional" && <span>provisional</span>}
        {gone && <span className="bad-text">{x.latest_status}</span>}
        {changed && !gone && <span className="warn-text">changed since this version</span>}
      </span>
      {changed && x.statement !== x.latest_statement && <details className="sk-fact-was"><summary>What it said when the skill was written</summary><p>{x.statement}</p></details>}
    </li>
  );
}

const FIELDS: [key: string, label: string, hint: string, rows: number][] = [
  ["description", "What it does", "One or two sentences. Apps searching for a skill read this first.", 2],
  ["applicability", "Use it when", "The situations it is for.", 3],
  ["exclusions", "Don't use it when", "Where it would mislead.", 3],
  ["instructions", "Steps", "What Claude does, in order. Markdown.", 16],
  ["inputs", "What you give it", "", 3],
  ["outputs", "What you get", "", 3],
];

/** The owner's own edit: saved as a new version, tested like any other. */
function EditSkill({ d, v, active, onCancel, onSaved }: { d: Row; v: Row; active?: Row; onCancel: () => void; onSaved: (t: string) => void }) {
  const [name, setName] = useState<string>(d.name);
  const [f, setF] = useState<Row>(() => Object.fromEntries(FIELDS.map(([k]) => [k, v[k] ?? ""])));
  const { run, busy } = useAction();
  const changed = Object.fromEntries(FIELDS.map(([k]) => k).filter((k) => (f[k] ?? "") !== (v[k] ?? "")).map((k) => [k, f[k]]));
  const renamed = name.trim() !== d.name && name.trim().length > 0;
  const dirty = renamed || Object.keys(changed).length > 0;
  const next = Math.max(...d.versions.map((x: Row) => x.version)) + 1;
  return (
    <form className="card sk-edit" onSubmit={async (e) => {
      e.preventDefault();
      const r = await run(() => api.post(`/skills/${d.id}/edit`, { ...changed, ...(renamed ? { name: name.trim() } : {}) }));
      if (!r) return;
      onSaved(r.version ? `Saved as version ${r.version}. ${r.test_job_id
        ? (active ? `Its test runs now; it replaces version ${active.version} if it does at least as well.` : "Its test runs now; it is used once it passes.")
        : "It waits for your decision."}` : "Renamed.");
    }}>
      <p className="sk-doc-note">Saving makes version {next} from version {v.version}. It keeps the facts it rests on, and its test decides whether it is used. If it doesn't pass, you can still use it.</p>
      <label htmlFor="sk-name">Name</label>
      <input id="sk-name" value={name} onChange={(e) => setName(e.target.value)} />
      {FIELDS.map(([k, label, hint, rows]) => (
        <Fragment key={k}><label htmlFor={`sk-${k}`}>{label}{hint && <span>{hint}</span>}</label>
          <textarea id={`sk-${k}`} rows={rows} className={k === "instructions" ? "mono-ish" : undefined} value={f[k]} onChange={(e) => setF({ ...f, [k]: e.target.value })} /></Fragment>))}
      <div className="row sk-edit-foot"><button type="submit" className="primary" disabled={busy || !dirty}>{Object.keys(changed).length ? `Save as version ${next}` : "Save"}</button>
        <button type="button" onClick={onCancel}>Cancel</button></div>
    </form>
  );
}

const WAYS = { claude: "Call Claude yourself", run: "Run it here", md: "SKILL.md" } as const;

/** How the owner's own apps use this skill over HTTP: always the version in use, with its facts as they stand now. */
function AppsModal({ d, active, onClose }: { d: Row; active: Row; onClose: () => void }) {
  const [way, setWay] = useState<keyof typeof WAYS>("claude");
  const base = `${window.location.origin}/api/v1`;
  const url = `${base}/skills/${d.slug}`;
  const code: Record<keyof typeof WAYS, string> = {
    claude: `import json
import urllib.request

import anthropic  # pip install anthropic
# Sign in once with: ant auth login   (or set ANTHROPIC_API_KEY)

SKILL = "${url}"

# The skill in use, with the facts it rests on as they stand now
skill = json.load(urllib.request.urlopen(SKILL))
facts = "\\n".join(
    f"- {f['statement']} ({f['confidence']} confidence)" for f in skill["facts"]
)
system = skill["system_prompt"] + "\\n\\n## Facts it rests on, as they stand now\\n" + facts
for warning in skill["warnings"]:
    print("warning:", warning)

client = anthropic.Anthropic()
reply = client.beta.messages.create(
    model="claude-opus-5-5",
    max_tokens=16000,
    betas=["server-side-fallback-2026-07-01"],
    fallbacks="default",  # if Claude declines, the API retries on a fallback model
    system=system,
    messages=[{"role": "user", "content": "Your task, with everything it needs"}],
)
if reply.stop_reason == "refusal":
    print("Claude declined:", reply.stop_details)
else:
    answer = next(b.text for b in reply.content if b.type == "text")
    print(answer)

    # Tell Intelligence the skill was used, so it counts and doesn't fade.
    # Later, say how it went: POST /api/v1/uses/<id> {"outcome": "kept"}
    report = {"app": "my-app", "version": skill["version"], "output": answer}
    urllib.request.urlopen(urllib.request.Request(
        SKILL + "/used",
        data=json.dumps(report).encode(),
        headers={"content-type": "application/json"},
    ))`,
    run: `# Start a run here, with your Intelligence's own Claude sign-in and memory
curl -s -X POST ${url}/run \\
  -H 'content-type: application/json' \\
  -d '{"input": "Your task, with everything it needs", "app": "my-app"}'
# → {"id": "…", "status": "queued", "done": false, …}

# Then ask until done is true; output holds the answer
curl -s ${base}/runs/RUN_ID

# Once you know how it went (kept, changed or dropped)
curl -s -X POST ${base}/uses/USE_ID \\
  -H 'content-type: application/json' -d '{"outcome": "kept"}'`,
    md: `# The skill as a portable SKILL.md, with its facts as they stand now
curl -s ${url}/SKILL.md

# Only the facts, to check whether any changed
curl -s ${url}/facts`,
  };
  const about: Record<keyof typeof WAYS, string> = {
    claude: "Your app fetches the skill and calls Claude itself. Fetch it each time, or at least daily: you always get the version in use and today's facts. Then it reports the use, so the skill counts as used and doesn't fade.",
    run: "Intelligence runs it for your app, like Run it on this page. Each run is listed under Details, Past runs, and in Research under your app's name.",
    md: "For tools that read Agent Skills files. The facts are written into the file, so fetch it again when they change.",
  };
  return (
    <Modal title="Use from your apps" onClose={onClose} wide>
      <div className="sk-apps">
        <p className="sk-doc-note">Apps on this computer can use <b>{d.name}</b> over HTTP. They always get version {active.version}, the one in use, and never a version still in its test. Its address: <code>{url}</code></p>
        <div className="segmented" role="radiogroup" aria-label="How your app uses it">
          {(Object.keys(WAYS) as (keyof typeof WAYS)[]).map((k) => (
            <button key={k} type="button" role="radio" aria-checked={way === k} className={way === k ? "on" : ""} onClick={() => setWay(k)}>{WAYS[k]}</button>))}
        </div>
        <p className="sk-doc-note">{about[way]}</p>
        <div className="sk-code"><pre>{code[way]}</pre>
          <button type="button" className="small" onClick={() => navigator.clipboard?.writeText(code[way]).then(() => toast("Copied"))}>Copy</button></div>
        <p className="sk-doc-note">Every skill in use is listed at <a href={`${base}/skills`} target="_blank" rel="noreferrer"><code>{base}/skills</code></a> (add <code>?q=words</code> to search), and <a href={base} target="_blank" rel="noreferrer"><code>{base}</code></a> describes the whole API.</p>
      </div>
    </Modal>
  );
}

function RunModal({ d, active, onClose }: { d: Row; active: Row; onClose: () => void }) {
  const [task, setTask] = useState("");
  const [useMemory, setUseMemory] = useState(true);
  const { run, busy } = useAction();
  return (
    <Modal title={`Run ${d.name}`} onClose={onClose}>
      <form className="sk-use" onSubmit={async (e) => {
        e.preventDefault();
        const r = await run(() => api.post(`/skills/${d.id}/apply`, { task, use_memory: useMemory }), "Started");
        if (r) go({ section: "studio", id: r.id });
      }}>
        <label htmlFor="sk-task">What should it work on?</label>
        <textarea id="sk-task" rows={8} autoFocus placeholder={active.inputs || "Paste the task and everything it needs."} value={task} onChange={(e) => setTask(e.target.value)} />
        <div className="row wrap"><button type="submit" className="primary" disabled={busy || task.trim().length < 3}>Run version {active.version}</button>
          <label className="inline"><input type="checkbox" checked={useMemory} onChange={(e) => setUseMemory(e.target.checked)} /> Use what it learned from earlier runs</label></div>
      </form>
    </Modal>
  );
}

function AskChange({ d, onClose, onDone }: { d: Row; onClose: () => void; onDone: (t: string) => void }) {
  const [change, setChange] = useState("");
  const { run, busy } = useAction();
  return (
    <Modal title="Ask Claude to change it" onClose={onClose}>
      <form className="sk-use" onSubmit={async (e) => {
        e.preventDefault();
        const r = await run(() => api.post(`/skills/${d.id}/change`, { change }));
        if (r) onDone("Claude is changing it. The new version is tested before it is used.");
      }}>
        <label htmlFor="sk-change">What should change?</label>
        <textarea id="sk-change" rows={5} autoFocus value={change} onChange={(e) => setChange(e.target.value)}
          placeholder="e.g. Ask for the sample sizes first, and say plainly when the data is too small to trust" />
        <p className="sk-doc-note">Claude rewrites the skill from your encyclopedia, keeping the facts it rests on and adding any the change needs. You'll see the new version here, with its test.</p>
        <div className="row"><button type="submit" className="primary" disabled={busy || change.trim().length < 5}>Ask Claude</button></div>
      </form>
    </Modal>
  );
}

function UseAnyway({ d, v, active, onClose, onDone }: { d: Row; v: Row; active?: Row; onClose: () => void; onDone: (t: string) => void }) {
  const [why, setWhy] = useState("");
  const { run, busy } = useAction();
  return (
    <Modal title={`Use version ${v.version} anyway?`} onClose={onClose}>
      <form className="sk-use" onSubmit={async (e) => {
        e.preventDefault();
        const r = await run(() => api.post(`/skill-versions/${v.id}/use`, { rationale: why }));
        if (r) onDone(`Version ${v.version} is in use.${active ? ` You can go back to version ${active.version} under Details, Versions.` : ""}`);
      }}>
        <p className="sk-doc-note">Its test set it aside. {active ? `It replaces version ${active.version}, which you can roll back to at any time.` : ""} Your reason is kept with the decision.</p>
        <label htmlFor="sk-why">Why? (optional)</label>
        <textarea id="sk-why" rows={3} autoFocus value={why} onChange={(e) => setWhy(e.target.value)} placeholder="e.g. The test cases expect the old wording" />
        <div className="row"><button type="submit" className="primary" disabled={busy}>Use version {v.version}</button><button type="button" onClick={onClose}>Cancel</button></div>
      </form>
    </Modal>
  );
}

function VersionBody({ v }: { v: Row }) {
  return (
    <>
      <p><b>{v.description}</b></p>
      <Markdown text={v.instructions} />
      <div className="grid2 small">
        <div><h3>Use it when</h3><Markdown text={v.applicability || "Not stated"} /></div>
        <div><h3>Don't use it when</h3><Markdown text={v.exclusions || "Not stated"} /></div>
        <div><h3>What you give it</h3><Markdown text={v.inputs || "Not stated"} /></div>
        <div><h3>What you get</h3><Markdown text={v.outputs || "Not stated"} /></div>
      </div>
      <p className="small muted">Tools: {v.permitted_tools.length ? v.permitted_tools.join(", ") : "none"} · content {v.content_hash}</p>
      {v.dependencies?.length > 0 && (
        <details><summary className="small">Grounded in {v.dependencies.length} claim(s)</summary>
          <ul className="small">{v.dependencies.map((x: Row, i: number) => x.claim_version_id ? (
            <li key={i}><a href={`#/${v.workspace_id ?? ""}/knowledge/${x.claim_id}`}>{x.statement}</a> (v{x.version}
              {x.latest_version !== x.version && <span className="warn-text">, now v{x.latest_version}</span>})</li>) :
            <li key={i}>principle {x.principle_version_id.slice(0, 8)}</li>)}</ul></details>
      )}
    </>
  );
}

function Versions({ d, reload, decides, onDecide }: { d: Row; reload: () => void; decides?: string; onDecide: () => void }) {
  const { run, busy } = useAction();
  const [open, setOpen] = useState<string | null>(d.versions.find((v: Row) => v.status === "candidate")?.id ?? d.active_version_id);
  return (
    <div>
      {d.versions.map((v: Row) => (
        <article key={v.id} className="version">
          <header><button className="version-toggle" aria-expanded={open === v.id} onClick={() => setOpen(open === v.id ? null : v.id)}>
            <b>Version {v.version}</b> {v.id === d.active_version_id ? <Badge tone="good">In use</Badge> : v.status === "candidate" ? <Badge tone="info">Proposed</Badge> : <Badge>{v.status}</Badge>}
            <span className="grow" /><When at={v.created_at} />
          </button></header>
          {open === v.id && (
            <div className="version-body">
              {v.status === "candidate" && v.gate && (
                <div className={`gate ${v.gate.ok ? "ok" : "blocked"}`}>
                  <b>{v.gate.ok ? "Can be approved" : "Can't be approved yet"}</b>
                  {v.gate.reasons.map((r: string) => <div key={r}>✕ {r}</div>)}
                  {v.gate.warnings.map((r: string) => <div key={r} className="warn-text">⚠ {r}</div>)}
                </div>
              )}
              <div className="row wrap">
                {v.status === "candidate" && <>
                  {v.id === decides ? <button className="primary" onClick={onDecide}>Test and decide</button>
                    : <button className="primary" disabled={busy} onClick={async () => {
                      const r = await run(() => api.post(`/skill-versions/${v.id}/evaluate`, { trials: 1 }), "The test is next in line");
                      if (r) go({ section: "studio", id: r.id });
                    }}>Run the test</button>}
                  <button disabled={busy} onClick={() => run(() => api.post(`/skills/${d.id}/generate-cases`, { version_id: v.id }), "An agent is writing more tests")}>
                    Write more tests</button>
                </>}
                <a className="button" href={`/api/skill-versions/${v.id}/export`} target="_blank" rel="noreferrer">SKILL.md</a>
                {v.status === "approved" && v.id !== d.active_version_id && <button disabled={busy} onClick={() => {
                  const why = prompt(`Roll back to v${v.version}? Rationale:`);
                  if (why) run(() => api.post(`/skills/${d.id}/rollback`, { to_version_id: v.id, rationale: why }), "Rolled back").then(reload);
                }}>Roll back to this</button>}
                {v.status !== "deprecated" && v.id !== d.active_version_id && v.status !== "candidate" && <button disabled={busy} onClick={() => {
                  const why = prompt("Deprecate this version? Rationale:");
                  if (why) run(() => api.post(`/skill-versions/${v.id}/deprecate`, { rationale: why }), "Deprecated").then(reload);
                }}>Deprecate</button>}
              </div>
              {v.status === "candidate" && (
                <details className="more-ways"><summary>{v.id === decides ? "Approve it with limits" : "Decide"}</summary>
                  <DecisionForm busy={busy} extra={[{ key: "scope", label: "What it may be used for (for a limited approval)" },
                    { key: "limitations", label: "Known limitations (optional)" }]}
                    options={[{ value: "approve", label: "Approve", tone: "good" }, { value: "narrow_scope", label: "Approve with limits" },
                      { value: "defer", label: "Not now" }, { value: "reject", label: "Reject", tone: "bad" }]}
                    onSubmit={(decision, rationale, x) => run(() => api.post(`/skill-versions/${v.id}/review`, {
                      decision, rationale, scope: x.scope || null, limitations: x.limitations ?? "" })).then((r) => {
                      if (r) { toast(`Decision: ${r.decision}${r.warnings?.length ? ` (warnings: ${r.warnings.join("; ")})` : ""}`); reload(); }
                    })} />
                </details>
              )}
              <VersionBody v={{ ...v, workspace_id: d.workspace_id }} />
              {v.parent_version_id && <p className="small muted">Derived from {d.versions.find((p: Row) => p.id === v.parent_version_id) ? `v${d.versions.find((p: Row) => p.id === v.parent_version_id).version}` : "a previous version"}
                {v.motivated_by?.reflections?.length ? ` · motivated by ${v.motivated_by.reflections.length} reflection(s)` : ""}</p>}
            </div>
          )}
        </article>
      ))}
    </div>
  );
}

function Cases({ d, reload }: { d: Row; reload: () => void }) {
  const [adding, setAdding] = useState(false);
  const [c, setC] = useState<Row>({ name: "", kind: "representative", input: "", must_include: "", must_not_include: "", rubric: "", critical: false });
  const { run, busy } = useAction();
  const lines = (s: string) => s.split("\n").map((x) => x.trim()).filter(Boolean);
  return (
    <div>
      <div className="row"><button onClick={() => setAdding(!adding)}>{adding ? "Close" : "Add a case"}</button>
        <span className="small muted">Sources: seed = synthetic library · author = written with the skill · independent = written blind · reflection = regression · user = yours</span></div>
      {adding && (
        <div className="form">
          <input placeholder="Name" value={c.name} onChange={(e) => setC({ ...c, name: e.target.value })} />
          <select value={c.kind} onChange={(e) => setC({ ...c, kind: e.target.value })}>
            {["representative", "negative", "boundary", "regression", "held_out"].map((k) => <option key={k}>{k}</option>)}</select>
          <textarea rows={6} placeholder="Input (self-contained)" value={c.input} onChange={(e) => setC({ ...c, input: e.target.value })} />
          <textarea rows={2} placeholder="Must include (one phrase per line)" value={c.must_include} onChange={(e) => setC({ ...c, must_include: e.target.value })} />
          <textarea rows={2} placeholder="Must not include (one per line)" value={c.must_not_include} onChange={(e) => setC({ ...c, must_not_include: e.target.value })} />
          <textarea rows={3} placeholder="Rubric criteria for the grader (one per line)" value={c.rubric} onChange={(e) => setC({ ...c, rubric: e.target.value })} />
          <label className="inline"><input type="checkbox" checked={c.critical} onChange={(e) => setC({ ...c, critical: e.target.checked })} /> critical (a failure blocks publication)</label>
          <button className="primary" disabled={busy || !c.name || !c.input} onClick={() => run(() => api.post(`/skills/${d.id}/cases`, {
            ...c, must_include: lines(c.must_include), must_not_include: lines(c.must_not_include), rubric: lines(c.rubric), synthetic: false,
          }), "Case added").then(() => { setAdding(false); reload(); })}>Save case</button>
        </div>
      )}
      <table className="cases">
        <thead><tr><th>Case</th><th>Kind</th><th>Source</th><th>Checks</th><td /></tr></thead>
        <tbody>{d.cases.map((x: Row) => (
          <tr key={x.id}>
            <td><details><summary>{x.name} {x.critical && <Badge tone="bad">critical</Badge>} {x.synthetic && <Badge tone="muted">synthetic</Badge>}</summary>
              <pre className="prompt small">{x.input}</pre></details></td>
            <td>{x.kind}</td><td>{x.source}</td>
            <td className="small">{[...x.checks.must_include.map((p: string) => `+${p}`), ...x.checks.must_not_include.map((p: string) => `−${p}`)].join(" ")}
              {x.checks.rubric.length > 0 && ` · ${x.checks.rubric.length} rubric`}</td>
            <td><button className="ghost small" disabled={busy} onClick={() => run(() => api.del(`/skills/${d.id}/cases/${x.id}`)).then(reload)}>detach</button></td>
          </tr>))}</tbody>
      </table>
    </div>
  );
}

function Evals({ d }: { d: Row }) {
  const [open, setOpen] = useState<string | null>(d.eval_runs[0]?.id ?? null);
  if (!d.eval_runs.length) return <Empty>No test has run yet.</Empty>;
  return (
    <div>
      {d.eval_runs.map((r: Row) => {
        const subject = d.versions.find((v: Row) => v.id === r.subject_id);
        return (
          <article key={r.id} className="version">
            <header onClick={() => setOpen(open === r.id ? null : r.id)}>
              <b>{r.subject_type === "skill_version" ? `v${subject?.version ?? "?"}` : "principle experiment"}</b> <Badge>{r.status}</Badge>
              {r.trials > 1 && <span className="small"> {r.trials} trials</span>}<span className="grow" /><When at={r.created_at} />
            </header>
            {open === r.id && <div className="version-body"><EvalSummary summary={r.summary} /><EvalResults id={r.id} /></div>}
          </article>
        );
      })}
    </div>
  );
}

function EvalResults({ id }: { id: string }) {
  const r = useLoad(() => api.get(`/eval-runs/${id}`), [id]);
  if (!r.data) return null;
  return (
    <details><summary className="small">Outputs and check results ({r.data.results.length})</summary>
      {r.data.results.map((x: Row) => (
        <div key={x.id} className="eval-result">
          <div><b>{x.case_name}</b> · {x.variant} · trial {x.trial} · {x.passed ? <span className="good-text">pass</span> : <span className="bad-text">fail</span>} ({Math.round(x.score * 100)}%)</div>
          <ul className="small">{x.checks.map((c: Row, i: number) => (
            <li key={i} className={c.met ? "good-text" : "bad-text"}>{c.met ? "✓" : "✕"} {c.type}: {c.item}{c.reason && <span className="muted">: {c.reason}</span>}</li>))}</ul>
          <details><summary className="small">output</summary><Markdown text={x.output} /></details>
        </div>
      ))}
    </details>
  );
}

function Executions({ d }: { d: Row }) {
  const [open, setOpen] = useState<string | null>(null);
  if (!d.executions.length) return <Empty>No executions yet.</Empty>;
  return (
    <div>{d.executions.map((e: Row) => (
      <article key={e.id} className="version">
        <header onClick={() => setOpen(open === e.id ? null : e.id)}>
          v{e.version} · {e.app && e.app !== "api" ? <b>{e.app}</b> : null}{e.app && e.app !== "api" ? " · " : ""}{e.input.slice(0, 80)} <span className="grow" />
          {(e.feedback ?? []).map((f: Row) => <Badge key={f.id}>{f.verdict}</Badge>)} <When at={e.created_at} />
        </header>
        {open === e.id && <div className="version-body">
          <pre className="prompt small">{e.input}</pre><Markdown text={e.output ?? ""} /><Feedback executionId={e.id} /></div>}
      </article>))}
    </div>
  );
}
