import { forceCenter, forceCollide, forceLink, forceManyBody, forceSimulation, type SimulationLinkDatum, type SimulationNodeDatum } from "d3-force";
import { useEffect, useMemo, useRef, useState } from "react";
import { api, type Row } from "../api";
import { go, type PageProps } from "../App";
import { Badge, Empty, PageHead, useLoad } from "../ui";

type N = SimulationNodeDatum & { id: string; type: string; label: string; status?: string };
type L = SimulationLinkDatum<N> & { type: string };

const COLORS: Record<string, string> = {
  claim: "var(--accent)", source: "var(--faint)", skill: "var(--good)", memory: "var(--ws-4)", decision: "var(--ws-2)",
  principle: "var(--ws-0)", topic: "var(--ws-3)",
};
const W = 1100, H = 720;

export default function Graph({ ws }: PageProps) {
  const g = useLoad(() => api.get(`/workspaces/${ws.id}/graph`), [ws.id]);
  const [q, setQ] = useState("");
  const results = useLoad(() => q.length > 1 ? api.get<Row[]>(`/workspaces/${ws.id}/search?q=${encodeURIComponent(q)}`) : Promise.resolve([]), [ws.id, q]);
  const [hidden, setHidden] = useState<Set<string>>(new Set());
  const [tick, setTick] = useState(0);
  const [hover, setHover] = useState<N | null>(null);
  const sim = useRef<ReturnType<typeof forceSimulation<N>> | null>(null);

  const { nodes, links } = useMemo(() => {
    const nodes: N[] = (g.data?.nodes ?? []).filter((n: Row) => !hidden.has(n.type)).map((n: Row) => ({ ...n }) as N);
    const ids = new Set(nodes.map((n) => n.id));
    const links: L[] = (g.data?.edges ?? []).filter((e: Row) => ids.has(e.from) && ids.has(e.to))
      .map((e: Row) => ({ source: e.from, target: e.to, type: e.type }));
    return { nodes, links };
  }, [g.data, hidden]);

  useEffect(() => {
    sim.current?.stop();
    const s = forceSimulation<N>(nodes)
      .force("link", forceLink<N, L>(links).id((d) => d.id).distance(70))
      .force("charge", forceManyBody().strength(-140))
      .force("center", forceCenter(W / 2, H / 2))
      .force("collide", forceCollide(14))
      .on("tick", () => setTick((t) => t + 1));
    sim.current = s;
    return () => { s.stop(); };
  }, [nodes, links]);
  void tick;
  const view = useMemo(() => {
    const xs = nodes.map((n) => n.x ?? W / 2), ys = nodes.map((n) => n.y ?? H / 2);
    if (!xs.length) return `0 0 ${W} ${H}`;
    const [x0, x1, y0, y1] = [Math.min(...xs), Math.max(...xs), Math.min(...ys), Math.max(...ys)];
    const w = Math.max(x1 - x0 + 320, 560), h = Math.max(y1 - y0 + 120, 360);
    return `${(x0 + x1) / 2 - w / 2} ${(y0 + y1) / 2 - h / 2} ${w} ${h}`;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [nodes, tick]);

  const open = (n: N) => {
    const [type, id] = [n.type, n.id.split(":")[1]];
    if (type === "topic") go({ section: "wiki", id });
    else if (type === "claim") go({ section: "knowledge", id });
    else if (type === "skill") go({ section: "skills", id });
    else if (type === "memory") go({ section: "memory" });
    else if (type === "principle") go({ section: "wisdom" });
    else if (type === "source") window.open((n as Row).url, "_blank");
  };

  return (
    <div className="page">
      <PageHead title="Graph" sub={<>How claims, sources, skills, memories, decisions and principles connect.</>}
        actions={<input className="wiki-search" placeholder="Search this workspace…" value={q} onChange={(e) => setQ(e.target.value)} />} />
      <div className="legend">
        {Object.entries(COLORS).map(([t, c]) => (
          <label key={t} className="inline small"><input type="checkbox" checked={!hidden.has(t)} onChange={() => {
            const h = new Set(hidden); if (h.has(t)) h.delete(t); else h.add(t); setHidden(h);
          }} /><span className="swatch" style={{ background: c }} />{t}</label>))}
      </div>
      {q.length > 1 && (
        <ul className="search-results card">{results.data?.map((r: Row) => (
          <li key={r.type + r.id}><Badge tone="muted">{r.type}</Badge> <a href={searchLink(ws.id, r)}>{r.label}</a> {r.status && <Badge>{r.status}</Badge>}</li>))}
          {results.data?.length === 0 && <li className="muted">No matches.</li>}</ul>
      )}
      {!g.data?.nodes?.length ? <Empty>The graph fills as you publish claims, build skills and record experience.</Empty> : (
        <div className="card" style={{ padding: 8 }}><svg className="graph" viewBox={view} style={{ maxHeight: "68vh" }}>
          {links.map((l, i) => {
            const s = l.source as N, t = l.target as N;
            return <line key={i} x1={s.x} y1={s.y} x2={t.x} y2={t.y} className={`edge ${l.type.toLowerCase()}`} />;
          })}
          {nodes.map((n) => (
            <g key={n.id} transform={`translate(${n.x ?? 0},${n.y ?? 0})`} onMouseEnter={() => setHover(n)} onMouseLeave={() => setHover(null)}
              onClick={() => open(n)} className="node">
              <circle r={n.type === "skill" ? 10 : n.type === "claim" ? 7 : 5} fill={COLORS[n.type]} opacity={n.status === "withdrawn" || n.status === "superseded" ? 0.35 : 1} />
              {(n.type === "skill" || hover?.id === n.id) && <text x={12} y={4}>{n.label}</text>}
            </g>
          ))}
        </svg></div>
      )}
      {hover && <div className="small muted">{hover.type}: {hover.label}</div>}
    </div>
  );
}

function searchLink(ws: string, r: Row): string {
  switch (r.type) {
    case "topic": return `#/${ws}/wiki/${r.id}`;
    case "claim": return `#/${ws}/knowledge/${r.id}`;
    case "skill": return `#/${ws}/skills/${r.id}`;
    case "memory": return `#/${ws}/memory`;
    case "principle": return `#/${ws}/wisdom`;
    case "finding": return `#/${ws}/studio/${r.job_id}`;
    default: return `#/${ws}/studio/${r.id}`;
  }
}
