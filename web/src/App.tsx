import { useEffect, useRef, useState } from "react";
import { flushSync } from "react-dom";
import { api, type Row } from "./api";
import { pageTitle, Toasts, useAction, useLoad, usePoll } from "./ui";
import { LiveProvider, RunningPill, useLive } from "./live";
import { Logo, useTab } from "./logo";
import Home from "./pages/Home";
import Ask from "./pages/Ask";
import Studio from "./pages/Studio";
import Knowledge from "./pages/Knowledge";
import Skills from "./pages/Skills";
import Memory from "./pages/Memory";
import Wisdom from "./pages/Wisdom";
import Reviews from "./pages/Reviews";
import Graph from "./pages/Graph";
import Status from "./pages/Status";
import Wiki from "./pages/Wiki";
import Worker from "./pages/Worker";
import Engine from "./pages/Engine";
import Encyclopedia from "./pages/Encyclopedia";
import Project from "./pages/Project";
import { setTheme, themeChoice, type ThemeChoice } from "./theme";

export type Route = { ws: string; section: string; id?: string };

export function parseHash(): Route {
  const [, ws = "", section = "home", id] = window.location.hash.replace(/^#/, "").split("/");
  return { ws: decodeURIComponent(ws), section: section || "home", id };
}

export function go(r: Partial<Route>) {
  const cur = parseHash();
  const n = { ...cur, ...r };
  if (r.section && r.section !== cur.section && !("id" in r)) n.id = undefined;
  window.location.hash = `/${n.ws}/${n.section}${n.id ? "/" + n.id : ""}`;
}

/** Focus the ask box. */
export const ASK_EVENT = "intelligence:ask";
const MAC = /Mac|iPhone|iPad/.test(navigator.platform);

/** Start a new question from anywhere: the field in the top bar, and ⌘K. */
function newQuestion() {
  const r = parseHash();
  if (r.section !== "home" && !(r.section === "ask" && !r.id)) go({ section: "ask", id: undefined });
  setTimeout(() => window.dispatchEvent(new Event(ASK_EVENT)), 40);
}

/** The five places. Every other page belongs to one of them (the Engine room holds the parts). */
const NAV: { key: string; label: string; hint: string; owns: string[]; icon: string }[] = [
  { key: "home", label: "Today", hint: "What changed and what needs you", owns: ["home", "reviews"],
    icon: '<path d="M3 11.5 12 4l9 7.5"/><path d="M5.5 10v9.5h13V10"/>' },
  { key: "ask", label: "Ask", hint: "Conversations: from your reviewed knowledge, or open with the web", owns: ["ask", "project"],
    icon: '<path d="M4 5.5h16v10H9l-5 4z"/>' },
  { key: "wiki", label: "Wiki", hint: "An encyclopedia written from your claims", owns: ["wiki"],
    icon: '<path d="M4 5h6.5a2.5 2.5 0 0 1 2.5 2.5V20a2 2 0 0 0-2-2H4z"/><path d="M20 5h-6.5A2.5 2.5 0 0 0 11 7.5"/><path d="M20 5v13h-7"/>' },
  { key: "skills", label: "Skills", hint: "Procedures Claude follows, written from your knowledge and tested", owns: ["skills"],
    icon: '<path d="M10 6.5h10M10 12h10M10 17.5h10"/><path d="m3.5 6.5 1.6 1.6 2.9-3M3.5 12l1.6 1.6 2.9-3M3.5 17.5l1.6 1.6 2.9-3"/>' },
  { key: "studio", label: "Research", hint: "Watch agents research, replay runs, review findings", owns: ["studio"],
    icon: '<circle cx="11" cy="11" r="6.5"/><path d="m20 20-4.2-4.2"/>' },
  { key: "engine", label: "Engine room", hint: "Every agent, the learning loop and the parts", owns: ["engine", "knowledge", "memory", "wisdom", "graph", "status", "worker", "encyclopedia"],
    icon: '<circle cx="12" cy="12" r="3"/><path d="M12 2.5v3M12 18.5v3M2.5 12h3M18.5 12h3M5.3 5.3l2.1 2.1M16.6 16.6l2.1 2.1M5.3 18.7l2.1-2.1M16.6 7.4l2.1-2.1"/>' },
];
const TITLES: Record<string, string> = {
  home: "Today", ask: "Ask", wiki: "Wiki", studio: "Research", engine: "Engine room", knowledge: "Knowledge",
  skills: "Skills", memory: "Memory", wisdom: "Wisdom", graph: "Graph", status: "Status", worker: "Worker", reviews: "Reviews", encyclopedia: "Encyclopedia", project: "Projects",
};
const KNOWN = new Set(Object.keys(TITLES));

export default function App() {
  return <LiveProvider><Shell /></LiveProvider>;
}

function Shell() {
  const [route, setRoute] = useState<Route>(parseHash());
  const current = useRef(route);
  useEffect(() => {
    // Moving between places settles the new view in (a View Transition); staying in one place just updates.
    const f = () => {
      const next = parseHash();
      const doc = document as Document & { startViewTransition?: (cb: () => void) => unknown };
      const still = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      const prev = current.current;
      current.current = next;
      if (prev.section === next.section && prev.ws === next.ws) return setRoute(next);
      if (!doc.startViewTransition || still) return setRoute(next);
      doc.startViewTransition(() => flushSync(() => setRoute(next)));
    };
    window.addEventListener("hashchange", f);
    return () => window.removeEventListener("hashchange", f);
  }, []);
  useEffect(() => {
    const k = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        newQuestion();
      }
    };
    window.addEventListener("keydown", k);
    return () => window.removeEventListener("keydown", k);
  }, []);
  const wss = useLoad(() => api.get<Row[]>("/workspaces"), []);
  const status = useLoad(() => api.get("/status"), []);
  usePoll(wss.reload, 15000);
  usePoll(status.reload, 15000);
  const { run, busy } = useAction();
  const running = useLive();
  const inboxTotal = (wss.data ?? []).reduce((n, w) => n + Number(w.inbox ?? 0), 0);
  useTab(running.length > 0, inboxTotal > 0, running[0]?.progress);
  const notFound = window.location.pathname !== "/" || !KNOWN.has(route.section);

  useEffect(() => {
    if (!notFound && !route.ws && wss.data?.length) go({ ws: wss.data[0].id, section: route.section || "home" });
  }, [route.ws, route.section, wss.data, notFound]);
  useEffect(() => {
    if (notFound) return pageTitle("Not found · Intelligence");
    const label = TITLES[route.section];
    // Pages with their own subject (a lesson, a conversation) set a more specific title themselves.
    pageTitle(`${label} · Intelligence`);
  }, [route.section, route.id, notFound]);

  if (wss.data && wss.data.length === 0) {
    return (
      <main className="welcome" id="main">
        <Logo size={64} />
        <h1>Welcome to Intelligence</h1>
        <p className="muted">No subjects yet. Seeding creates three to start with (e-commerce SEO, RNA-seq design, wine
          sensory analysis), each with a first research question and a synthetic evaluation library. Nothing runs until you start it.</p>
        <button className="primary" disabled={busy} onClick={() =>
          run(() => api.post("/seed"), "Subjects created").then(wss.reload)}>Create subjects</button>
        <Toasts />
      </main>
    );
  }
  const ws = wss.data?.find((w) => w.id === route.ws) ?? wss.data?.[0];
  const wsId = ws?.id ?? route.ws;
  const blocked = status.data?.blocked_until as number | null | undefined;
  const alive = (status.data?.workers ?? []).some((w: Row) => w.alive);
  const active = notFound ? undefined : NAV.find((n) => n.owns.includes(route.section))?.key;

  return (
    <div className="shell">
      <a className="skip" href="#main">Skip to content</a>
      <header className="topbar">
        <a className="brand" href={`#/${wsId}/home`} aria-label="Intelligence, Today"><Logo on={running.length > 0} /><span className="tl">Intelligence</span></a>
        <nav className="nav" aria-label="Main">
          {NAV.map((n) => (
            <a key={n.key} className={active === n.key ? "active" : ""} aria-current={active === n.key ? "page" : undefined}
              href={`#/${wsId}/${n.key}`} title={n.hint}>
              {n.label}
              {n.key === "home" && inboxTotal > 0 && <span className="count" aria-label={`${inboxTotal} decisions waiting`}>{inboxTotal}</span>}
            </a>
          ))}
        </nav>
        <span className="grow" />
        <RunningPill ws={wsId} />
        <EngineState blocked={blocked} alive={alive} known={!!status.data} lost={!!status.error} ws={wsId} />
        <button className="ask-new" onClick={newQuestion} title="Ask a new question" aria-keyshortcuts={MAC ? "Meta+K" : "Control+K"}>
          <svg aria-hidden="true" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
            <path d="M21 12a8 8 0 0 1-11.5 7.2L4 20.5l1.3-4.7A8 8 0 1 1 21 12z" /></svg>
          <span className="tl">Ask a new question</span><span className="key" aria-hidden="true">{MAC ? "⌘K" : "Ctrl K"}</span></button>
        <ThemeMenu />
      </header>
      <main className="main" id="main" tabIndex={-1}>
        {status.data && !alive && route.section !== "engine" && !notFound && (
          <div className="notice warn">No worker is running, so research and articles will wait. Start one with
            <code>python -m intelligence worker</code> or run <code>python -m intelligence up</code>.</div>
        )}
        {notFound ? <NotFound ws={wsId} /> : ws && <Page route={route} ws={ws} reloadWs={wss.reload} />}
      </main>
      <nav className="tabbar" aria-label="Main">
        {NAV.map((n) => (
          <a key={n.key} className={active === n.key ? "active" : ""} aria-current={active === n.key ? "page" : undefined}
            href={`#/${wsId}/${n.key}`}>
            <svg aria-hidden="true" width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8"
              strokeLinecap="round" strokeLinejoin="round" dangerouslySetInnerHTML={{ __html: n.icon }} />
            <span>{n.key === "engine" ? "Engine" : n.label}</span>
            {n.key === "home" && inboxTotal > 0 && <i className="tab-dot" aria-hidden="true" />}
          </a>
        ))}
      </nav>
      <Toasts />
    </div>
  );
}

/** The engine when nothing runs: a quiet "Idle", or what is wrong, in words. Hidden while an agent runs. */
function EngineState({ blocked, alive, known, lost, ws }: { blocked?: number | null; alive: boolean; known: boolean; lost: boolean; ws: string }) {
  const running = useLive();
  if (running.length || (!known && !lost)) return null;
  const tone = lost ? "bad" : blocked ? "warn" : alive ? "good" : "bad";
  const text = lost ? "No connection" : blocked ? `Limited until ${new Date(blocked * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`
    : alive ? "Idle" : "Worker off";
  return (
    <a className={`status-pill ${tone}`} href={`#/${ws}/engine`} title="Open the Engine room" aria-label={`Engine: ${text}. Open the Engine room`}>
      <span className="pip" aria-hidden="true" /><span className="tl">{text}</span>
    </a>
  );
}

function Page({ route, ws, reloadWs }: { route: Route; ws: Row; reloadWs: () => void }) {
  const props = { ws, id: route.id, reloadWs };
  switch (route.section) {
    case "ask": return <Ask {...props} />;
    case "wiki": return <Wiki {...props} />;
    case "studio": return <Studio {...props} />;
    case "engine": return <Engine {...props} />;
    case "knowledge": return <Knowledge {...props} />;
    case "skills": return <Skills {...props} />;
    case "memory": return <Memory {...props} />;
    case "wisdom": return <Wisdom {...props} />;
    case "reviews": return <Reviews {...props} />;
    case "graph": return <Graph {...props} />;
    case "status": return <Status {...props} />;
    case "worker": return <Worker {...props} />;
    case "encyclopedia": return <Encyclopedia {...props} />;
    case "project": return <Project {...props} />;
    default: return <Home {...props} />;
  }
}

export type PageProps = { ws: Row; id?: string; reloadWs: () => void };


function NotFound({ ws }: { ws: string }) {
  return (
    <div className="page narrow not-found">
      <p className="nf-code mono" aria-hidden="true" data-code="404" />
      <h1>Nothing is written here</h1>
      <p className="muted">This address doesn't match a page. If you followed a link to a claim or a page, it may have
        been withdrawn or reorganised; its history is kept.</p>
      <div className="row">
        <a className="button primary" href={`/#/${ws}/home`}>Go to Today</a>
        <a className="button" href={`/#/${ws}/ask`}>Ask a question</a>
        <a className="button" href={`/#/${ws}/wiki`}>Browse the wiki</a>
      </div>
    </div>
  );
}

const icon = (d: string) => (
  <svg aria-hidden="true" width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9"
    strokeLinecap="round" strokeLinejoin="round" dangerouslySetInnerHTML={{ __html: d }} />
);
const THEME_ICON: Record<ThemeChoice, ReturnType<typeof icon>> = {
  light: icon('<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>'),
  dark: icon('<path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"/>'),
  system: icon('<rect x="3" y="4" width="18" height="12" rx="2"/><path d="M8 20h8M12 16v4"/>'),
};

function ThemeMenu() {
  const [choice, setChoice] = useState<ThemeChoice>(themeChoice());
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null), button = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (!open) return;
    const out = (e: PointerEvent) => { if (!root.current?.contains(e.target as Node)) setOpen(false); };
    document.addEventListener("pointerdown", out);
    return () => document.removeEventListener("pointerdown", out);
  }, [open]);
  const name = (c: ThemeChoice) => c[0].toUpperCase() + c.slice(1);
  const close = () => { setOpen(false); button.current?.focus(); };
  return (
    <div className="theme-menu" ref={root} onKeyDown={(e) => { if (e.key === "Escape" && open) close(); }}
      onBlur={(e) => { if (e.relatedTarget && !root.current?.contains(e.relatedTarget as Node)) setOpen(false); }}>
      <button ref={button} className="round" aria-label={`Theme: ${name(choice)}. Change`} title="Theme" aria-expanded={open} onClick={() => setOpen(!open)}>{THEME_ICON[choice]}</button>
      {open && (
        <div className="theme-pop" role="group" aria-label="Theme">
          {(["light", "dark", "system"] as ThemeChoice[]).map((c) => (
            <button key={c} aria-pressed={choice === c} onClick={() => { setTheme(c); setChoice(c); close(); }}>{THEME_ICON[c]}{name(c)}</button>))}
        </div>)}
    </div>
  );
}
