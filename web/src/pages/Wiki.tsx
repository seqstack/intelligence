import { type CSSProperties, Fragment, useEffect, useMemo, useRef, useState } from "react";
import { api, type Row } from "../api";
import { go, type PageProps } from "../App";
import { Badge, Empty, Modal, useAction, useLoad, usePoll, useTitle, When } from "../ui";
import { SelectionPopover } from "../challenge";
import { CitedMarkdown, FactBox, FinishBar, LessonBody, LessonChips, LessonRail, PathLine, ReviewQueue } from "./Lesson";
import { ChapterCards } from "../wiki/Cards";
import { ChapterRow, GapItem, PageItem } from "../wiki/Contents";
import { about, about as aboutPage, bannerUrl, bookOf } from "../wiki/outline";
import { CreateBanner } from "../wiki/CreateBanner";
import { StylePicker } from "../wiki/StylePicker";
import { Shelf } from "../wiki/Shelf";
import { PageSkills } from "../skill/Library";
import "../wiki/wiki.css";

const some = (n: number, one: string) => `${n} ${one}${n === 1 ? "" : "s"}`;

let stylesCache: Promise<Row[]> | null = null;
function useStyles(): Record<string, Row> {
  const s = useLoad(() => (stylesCache ??= api.get<Row[]>("/banner-styles")), []);
  return useMemo(() => Object.fromEntries((s.data ?? []).map((x) => [x.key, x])), [s.data]);
}

export default function Wiki(props: PageProps) {
  if (props.id === "review") return <ReviewQueue ws={props.ws.id} />;
  return props.id ? <TopicPage key={props.id} {...props} id={props.id} /> : <WikiIndex {...props} />;
}

// --------------------------------------------------------------------------- index

const lastPicked: Record<string, string | null> = {}; // so that coming back from a page shows the same chapter

function WikiIndex({ ws }: PageProps) {
  const [pick, setPick] = useState<{ ws: string; id: string | null }>({ ws: ws.id, id: lastPicked[ws.id] ?? null });
  const shelf = useRef<HTMLDivElement>(null);
  const [text, setText] = useState("");
  const [q, setQ] = useState("");
  useEffect(() => {
    const t = setTimeout(() => setQ(text.trim()), 250);
    return () => clearTimeout(t);
  }, [text]);
  const idx = useLoad(() => api.get(`/workspaces/${ws.id}/wiki?all=true`), [ws.id]);
  const hits = useLoad(() => (q ? api.get(`/workspaces/${ws.id}/wiki?q=${encodeURIComponent(q)}`) : Promise.resolve(null)), [ws.id, q]);
  const { run, busy } = useAction();
  const d = idx.data;
  const pending = d?.pending ?? {};
  const researching = (d?.gaps ?? []).some((g: Row) => RUNNING.includes(g.research?.status));
  usePoll(idx.reload, Object.keys(pending).length > 0 ? 5000 : 15000, Object.keys(pending).length > 0 || researching);

  const topics: Row[] = d?.topics ?? [];
  const book = useMemo(() => bookOf(d?.topics ?? [], d?.gaps ?? []), [d]);
  const { chapters, loose } = book;
  const known = topics.filter((t) => t.learned).length;
  const waiting = !!d?.organize_at;
  const mins = waiting ? Math.max(1, Math.ceil((new Date(d.organize_at).getTime() - Date.now()) / 60000)) : 0;
  const working = [
    pending.wiki_organize && !waiting && "organising the pages",
    pending.topic_article && `writing ${some(pending.topic_article, "page")}`,
    pending.topic_banner && `drawing ${some(pending.topic_banner, "banner")}`,
    pending.wiki_rebuild && "rebuilding the wikis as one encyclopedia",
  ].filter(Boolean);
  const organise = () => run(() => api.post(`/workspaces/${ws.id}/wiki/organize`), "Organising the wiki").then(idx.reload);
  const draw = { ws: ws.id, writing: !!pending.topic_article,
    research: (g: Row) => <GapResearch ws={ws.id} gap={g} job={g.research} /> };
  const first = chapters.findIndex((c) => c.pages.some((p) => !p.learned));
  const found: Row[] = hits.data?.topics ?? [];
  const hasShelf = chapters.filter((c) => c.pages.length > 1).length > 1 && chapters.length <= 16;
  const pickedId = pick.ws === ws.id ? pick.id : lastPicked[ws.id];
  const picked = hasShelf ? chapters.findIndex((c) => c.page.id === pickedId) : -1;
  const choose = (id: string | null) => {
    lastPicked[ws.id] = id; setPick({ ws: ws.id, id });
    if (id) requestAnimationFrame(() => { // bring the pages into view, with the shelf still above them
      const cards = document.querySelector(".chapter-cards");
      if (cards && cards.getBoundingClientRect().bottom > innerHeight) shelf.current?.scrollIntoView({
        behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
    });
  };

  return (
    <div className="page book-page">
      <header className="book-head">
        <div><h1>Encyclopedia</h1>
          <p>{!d ? "Loading…" : <>{some(topics.length, "page")}{chapters.length > 1 && ` in ${chapters.length} areas`}, from {some(d.claims_total, "checked claim")}.
            {known > 0 && ` You have learned ${known}.`}{d.claims_unassigned > 0 && ` ${some(d.claims_unassigned, "claim")} not on a page yet.`}</>}</p></div>
        <div className="book-find">
          <input type="search" placeholder={topics.length ? `Search ${some(topics.length, "page")}` : "Search"} value={text}
            onChange={(e) => setText(e.target.value)} aria-label={d?.encyclopedia ? "Search the encyclopedia" : "Search the wiki"} />
          {d?.recall_due > 0 && <a className="button primary" href={`#/${ws.id}/wiki/review`}>Review {d?.recall_due} due</a>}
        </div>
      </header>
      {waiting && <div className="wiki-working">Your knowledge changed. Claude will organise the wiki in about {mins} min,
        once you've had time to finish reviewing. <button className="link-button" disabled={busy} onClick={organise}>Organise now</button></div>}
      {working.length > 0 && <div className="wiki-working"><span className="pulse" /> Claude is {working.join(" and ")}.</div>}

      {d && d.claims_total === 0 && (
        <Empty>The wiki is written from reviewed knowledge. Accept findings in Research and pages will appear here.</Empty>)}
      {d && d.claims_total > 0 && topics.length === 0 && !pending.wiki_organize && (
        <Empty>No pages yet. <button className="primary" disabled={busy} onClick={organise}>
          Organise {some(d.claims_total, "claim")} into pages</button></Empty>)}

      {q ? (hits.data && (found.length ? <section aria-label={`Pages that match ${q}`}><ul className="found">{found.map((t) => (
        <li key={t.id}><a href={`#/${ws.id}/wiki/${t.id}`}><span><b>{t.title}</b>{t.under && <small>In {t.under}</small>}
          {t.type_name && <small>{t.type_name}</small>}</span><p>{about(t)}</p></a></li>))}</ul></section>
        : <Empty>No page matches “{q}”.</Empty>)) : <>
        {hasShelf && <div className="shelf-place" ref={shelf}><Shelf key={ws.id} ws={ws.id} chapters={chapters} picked={picked} onPick={choose} />
          <p role="status" className="sr-only">{picked >= 0 ? `Showing the pages of ${chapters[picked].page.title}` : ""}</p></div>}
        {picked >= 0 && <ChapterCards c={chapters[picked]} at={picked} of={chapters.length} reload={idx.reload} showAll={() => choose(null)} {...draw} />}
        <div className={`contents${picked >= 0 ? " one" : ""}`}>
          {chapters.map((c, i) => <ChapterRow key={c.page.id} c={c} open={i === first} {...draw} />)}
          {loose.length > 0 && <section className="chapter" aria-labelledby="loose-h"><header><h2 id="loose-h">{chapters.length ? "More pages" : "Pages"}</h2>
            <p>{chapters.length ? "Not part of a chapter yet." : "They become chapters when there is more to group."}</p></header>
            <ul className="pages" style={{ "--cols": 3 } as CSSProperties}>{loose.map((p) => <PageItem key={p.id} p={p} {...draw} />)}</ul></section>}
          {book.gaps.length > 0 && <section className="chapter" aria-labelledby="gaps-h"><header><h2 id="gaps-h">Not covered yet</h2>
            <p>Topics the encyclopedia seems to need.</p></header>
            <ul className="pages" style={{ "--cols": 3 } as CSSProperties}>{book.gaps.map((g) => <GapItem key={g.id} g={g} note={false} {...draw} />)}</ul></section>}
        </div>
      </>}

      {d && d.claims_total > 0 && (
        <footer className="book-foot">
          <label><input type="checkbox" checked={d.auto_wiki} onChange={(e) =>
            run(() => api.patch(`/workspaces/${ws.id}/config`, { config: { auto_wiki: e.target.checked } }),
              e.target.checked ? "The wiki will keep itself organised" : "Automatic organising is off").then(idx.reload)} />
            Keep the wiki organised when claims are accepted or revised</label>
          <button disabled={busy || (!!pending.wiki_organize && !waiting)} onClick={organise}>{pending.wiki_organize && !waiting ? "Organising…" : "Organise now"}</button>
        </footer>
      )}
    </div>
  );
}

function ResearchButton({ ws, prompt, label = "Research this" }: { ws: string; prompt: string; label?: string }) {
  const { run, busy } = useAction();
  return (
    <button className="small" disabled={busy} onClick={async () => {
      const r = await run(() => api.post(`/workspaces/${ws}/jobs`, { prompt, mode: "auto" }), "Research queued");
      if (r) go({ section: "studio", id: r.id });
    }}>{label}</button>
  );
}

const RUNNING = ["queued", "running", "paused", "verifying"];

/** Research for a gap: its run while it goes, then its findings or results; a button only when none has started
 *  (or the last one failed). Runs are linked to the gap, so the gap's page and its parent see what came of them. */
export function GapResearch({ ws, gap, job, onStarted }: { ws: string; gap: Row; job?: Row | null; onStarted?: () => void }) {
  const { run, busy } = useAction();
  if (job && RUNNING.includes(job.status))
    return <a className="small gap-run" href={`#/${ws}/studio/${job.id}`}><span className="pulse" /> {job.status === "queued" ? "Research queued" : job.status === "verifying" ? "Checking findings" : "Researching"}</a>;
  if (job && job.pending > 0)
    return <a className="small gap-run" href={`#/${ws}/studio/${job.id}`}>{job.pending} {job.pending === 1 ? "finding" : "findings"} to review</a>;
  if (job && job.published > 0)
    return <a className="small gap-run" href={`#/${ws}/studio/${job.id}`} title="They are placed on pages the next time the wiki is organised">
      {job.published} new {job.published === 1 ? "claim" : "claims"} · going into the wiki</a>;
  if (job && job.status !== "failed")
    return <a className="small gap-run muted" href={`#/${ws}/studio/${job.id}`}>Researched, nothing published · see why</a>;
  return (
    <button className="small" disabled={busy} onClick={async () => {
      const r = await run(() => api.post(`/topics/${gap.id}/research`, { question: `${gap.title}. ${gap.gap_reason ?? ""}`.trim() }), "Research queued");
      if (r) { onStarted?.(); go({ section: "studio", id: r.id }); }
    }}>{job?.status === "failed" ? "Try again" : "Research this"}</button>
  );
}

// --------------------------------------------------------------------------- topic page

/** Pages reached through a redirect, so the new page can say where the reader came from. */
const redirectedFrom: Record<string, Row> = {};

function TopicPage({ ws, id }: PageProps & { id: string }) {
  const t = useLoad(() => api.get(`/topics/${id}`), [id]);
  useTitle([t.data?.title, "Wiki"]);
  const moved: Row | undefined = t.data?.redirect;
  useEffect(() => {
    if (!moved) return;
    redirectedFrom[moved.to] = { title: t.data!.title, reason: moved.reason };
    window.location.replace(`#/${ws.id}/wiki/${moved.to}`);
  }, [moved, ws.id, t.data]);
  const from = redirectedFrom[id];
  const styles = useStyles();
  const { run, busy } = useAction();
  const [pick, setPick] = useState("");
  const [history, setHistory] = useState(false);
  const [about, setAbout] = useState(false);
  const [picking, setPicking] = useState(false);
  const [editing, setEditing] = useState(false);
  const articleRef = useRef<HTMLElement>(null);
  const d = t.data;
  const jobs: Row[] = d?.pending_jobs ?? [];
  const drawing = jobs.some((j) => j.kind === "topic_banner");
  const writing = jobs.some((j) => j.kind === "topic_article");
  usePoll(t.reload, 4000, jobs.length > 0 || RUNNING.includes(d?.gap_research?.status));
  usePoll(t.reload, 15000, !!d?.skill_work?.writing);  // a skill being written or tested from this page

  if (t.error) return <div className="page"><Empty>{t.error}</Empty></div>;
  if (!d || moved) return <div className="page"><Empty>{moved ? `Moved to ${moved.title}…` : "Loading…"}</Empty></div>;

  const style = d.banner ? styles[d.banner.style_key] : undefined;
  const art = d.article;
  const lesson = art?.lesson;
  const enc: Row | undefined = d.encyclopedia;
  const steps: Row[] = d.path?.steps ?? [], kids: Row[] = enc ? enc.children : steps.filter((s) => s.parent_id === id);
  const usable: number = enc ? enc.writable_claims ?? d.claims.length : d.claims.length;
  const part: Row | undefined = d.trail.length > 1 ? d.trail[d.trail.length - 1] : undefined;
  const hero = d.banner || d.gets_banner; // elsewhere the title stays large until there is one
  const available = Object.values(styles).filter((s) => s.available);
  const regenerate = () => run(() => api.post(`/topics/${id}/banner`, { style_key: pick || null }),
    pick ? `Drawing a ${styles[pick]?.name} banner` : "Drawing a new banner in a random style").then(t.reload);

  return (
    <div className="page wiki topic">
      <nav className="crumbs small" aria-label="Where you are">
        {d.trail.length === 0 ? <a href={`#/${ws.id}/wiki`}>Encyclopedia</a> : d.trail.map((p: Row, i: number) => (
          <Fragment key={p.id}>{i > 0 && <span aria-hidden="true">/</span>}
            <a className={i ? "" : "crumb-chapter"} href={`#/${ws.id}/wiki/${p.id}`}>{!i && p.banner_id && <img className="crumb-art" src={bannerUrl(p.banner_id)} alt="" />}{p.title}</a></Fragment>))}
      </nav>

      {d.path && <PathLine ws={ws.id} path={d.path} />}
      {hero && <><figure className="hero">
        {d.banner
          ? <img src={bannerUrl(d.banner.id)} alt={d.banner.alt} />
          : <div className="hero-empty">{drawing ? <><span className="pulse" /> Drawing a banner…</> :
              "No banner yet"}</div>}
        <div className="hero-scrim" />
        {drawing && d.banner && <div className="hero-busy"><span className="pulse" /> Drawing a new one…</div>}
      </figure>
      <div className="hero-caption small">
        {d.banner ? (
          <span>Generated · in the style of <b>{style?.name ?? d.banner.style_key}</b>
            {style?.era && <span className="muted"> · {style.era}</span>}
            {" · "}<button className="link-button" aria-expanded={about} onClick={() => setAbout(!about)}>
              {about ? "Hide" : "About this banner"}</button></span>
        ) : <span className="muted">Banners are illustrated by Claude in one of {available.length} historical and modern styles.</span>}
        <span className="grow" />
        <button type="button" className="style-button" aria-expanded={picking} disabled={d.banner_locked}
          onClick={() => setPicking(!picking)} title="Choose the style for the next banner">
          {styles[pick]?.swatch ? <img src={styles[pick].swatch} alt="" /> : <span className="style-button-dice" aria-hidden="true" />}
          <span><span className="muted">Style:</span> {styles[pick]?.name ?? "Surprise me"}</span>
          <svg viewBox="0 0 12 12" width="10" height="10" aria-hidden="true"><path d={picking ? "M2 8l4-4 4 4" : "M2 4l4 4 4-4"} fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" /></svg>
        </button>
        <button disabled={busy || drawing || d.banner_locked} onClick={regenerate}
          title={d.banner_locked ? "Unlock the banner to regenerate it" : "Draw a new banner"}>
          {drawing ? "Drawing…" : d.banner ? "Regenerate" : "Draw banner"}</button>
        {d.banner && <button className={d.banner_locked ? "on" : ""} disabled={busy} aria-pressed={d.banner_locked}
          onClick={() => run(() => api.post(`/topics/${id}/banner/lock`, { locked: !d.banner_locked }),
            d.banner_locked ? "Banner unlocked" : "Banner locked: it stays until you unlock it").then(t.reload)}>
          {d.banner_locked ? "Locked" : "Lock"}</button>}
        {d.banners.length > 1 && <button className="ghost" onClick={() => setHistory(!history)}>
          {history ? "Hide" : "Earlier"} ({d.banners.length - 1})</button>}
      </div>
      {picking && !d.banner_locked && (
        <StylePicker styles={Object.values(styles)} value={pick} onPick={setPick} onClose={() => setPicking(false)}
          disabled={busy || drawing} drawLabel={drawing ? "Drawing…" : pick ? `Draw in ${styles[pick]?.name}` : "Draw in a random style"}
          onDraw={() => { setPicking(false); regenerate(); }} />
      )}
      {about && d.banner && (
        <aside className="banner-about" aria-label="About this banner">
          <div>
            <h4>The style</h4>
            <p><b>{style?.name}</b>{style?.era && <span className="muted"> · {style.era}</span>}</p>
            <p>{style?.about}</p>
          </div>
          {d.banner.brief && <div>
            <h4>What it shows</h4>
            <p>{d.banner.brief}</p>
          </div>}
          {d.banner.renderer === "image" && <div>
            <h4>How this one was painted</h4>
            <p>Claude wrote the prompt below; FLUX.1 [schnell], an open image model running on this Mac, painted it.
              Painterly styles need a model that paints pixels, which Claude does not do.</p>
            {d.banner.prompt && <blockquote className="small">{d.banner.prompt}</blockquote>}
          </div>}
          <div>
            <h4>How banners are made</h4>
            <p>Claude illustrates each banner from the topic's summary, in one of {available.length} historical
              and modern styles picked at random, avoiding styles that nearby topics already use. Graphic styles Claude draws
              itself; painterly ones it describes for a local image model to paint. It's a visual cue to help you
              recognise and remember the topic. It carries no information of its own, and nothing in it is evidence.</p>
            <p className="muted">Regenerate for another style, choose one from the list, or Lock to keep this one.</p>
          </div>
        </aside>
      )}
      {history && d.banners.length > 0 && (
        <div className="banner-history">
          {d.banners.map((b: Row) => (
            <button key={b.id} className={b.id === d.banner_id ? "on" : ""} disabled={busy || b.id === d.banner_id}
              title={b.brief} onClick={() => run(() => api.post(`/topics/${id}/banner/select`, { banner_id: b.id }),
                "Banner restored").then(t.reload)}>
              <img src={bannerUrl(b.id)} alt={b.alt} loading="lazy" />
              <span>{styles[b.style_key]?.name ?? b.style_key}</span>
            </button>
          ))}
        </div>
      )}

      </>}

      <header className={`topic-title${hero ? "" : " plain"}`}>
        <div>
          {lesson && <LessonChips ws={ws.id} d={d} />}
          {!lesson && enc && <div className="lesson-chips"><span className="lchip type">{enc.type.name}</span></div>}
          <h1>{d.title}</h1>
          {from && <p className="redirected small muted">(Redirected from <b>{from.title}</b>{from.reason ? `: ${from.reason}` : ""})</p>}
          {lesson && art.lede ? <p className="lede"><CitedMarkdown text={art.lede} citations={art.citations} inline /></p> : d.summary && <p className="muted">{d.summary}</p>}
          {d.kind === "gap" && <p className="muted">{d.gap_reason}</p>}
        </div>
        <div className="topic-tools">
          {!hero && d.kind !== "gap" && <CreateBanner p={{ ...d, drawing }} reload={t.reload} className="ghost small" />}
          <button className="ghost small" onClick={() => setEditing(true)}>Edit</button></div>
      </header>

      <div className="topic-layout">
        <article className="article" ref={articleRef}>
          {art && <SelectionPopover root={articleRef} citations={art.citations} ws={ws.id} topicId={id} onFlagged={t.reload} />}
          {d.kind === "gap" ? (
            <div className="gap-cta"><p>{d.gap_research?.published > 0
              ? `Research for this found ${d.gap_research.published} verified ${d.gap_research.published === 1 ? "claim" : "claims"}. They are placed on pages the next time the wiki is organised, and this gap goes once they cover it.`
              : "Your reviewed knowledge doesn't cover this yet."}</p>
              <GapResearch ws={ws.id} gap={d} job={d.gap_research} onStarted={t.reload} /></div>
          ) : art ? (
            <>
              {art.status === "stale" && (
                <div className="banner warn row">
                  <span className="grow">Some of this page's claims changed since it was written.</span>
                  <button className="small" disabled={busy || writing} onClick={() =>
                    run(() => api.post(`/topics/${id}/article`), "Rewriting the article").then(t.reload)}>
                    {writing ? "Rewriting…" : "Rewrite"}</button>
                </div>
              )}
              {lesson ? <>
                <LessonBody ws={ws.id} d={d} reload={t.reload} />
                <FinishBar ws={ws.id} d={d} reload={t.reload} />
                <p className="small muted">Version {art.version} · written <When at={art.created_at} /> from {art.citations.length} claims.
                  Facts come only from your reviewed claims; everything else is Claude explaining them.</p>
              </> : <>
              {art.lede && <p className="lede"><CitedMarkdown text={art.lede} citations={art.citations} inline /></p>}
              <CitedMarkdown text={art.body_md} citations={art.citations} className="article-body" />
              {art.open_questions?.length > 0 && (
                <section className="open-q">
                  <h2>Open questions</h2>
                  <ul>{art.open_questions.map((q: string) => (
                    <li key={q}><span className="grow">{q}</span> <ResearchButton ws={ws.id} prompt={q} label="Research" /></li>))}</ul>
                </section>
              )}
              <section className="citations">
                <h2>Sources</h2>
                <ol>
                  {art.citations.map((c: Row) => (
                    <li key={c.n} id={`cite-${c.n}`}>
                      <a href={`#/${ws.id}/knowledge/${c.claim_id}`}>{c.statement}</a>
                      {c.changed && <> <Badge tone="warn">changed since</Badge></>}
                      {c.status === "provisional" && <> <Badge tone="warn">provisional</Badge></>}
                      <div className="small muted">{(c.sources ?? []).map((s: Row, i: number) => (
                        <span key={i}>{i > 0 && " · "}<a href={s.url} target="_blank" rel="noreferrer">{s.domain}</a>
                          {s.relation === "challenges" && " (challenges)"}</span>))}</div>
                    </li>))}
                </ol>
              </section>
              <p className="small muted">Version {art.version} · written <When at={art.created_at} /> from {art.citations.length} claims.
                Claude writes these pages only from your reviewed claims.</p>
              <div className="banner info row"><span className="grow">This page was written in an older format.</span>
                <button className="small" disabled={busy || writing} onClick={() =>
                  run(() => api.post(`/topics/${id}/article`), "Rewriting it in the new format").then(t.reload)}>
                  {writing ? "Rewriting…" : "Rewrite it"}</button></div>
              </>}
            </>
          ) : (
            <>
              <div className="gap-cta">
                {writing ? <p><span className="pulse" /> Claude is writing this page from {some(usable, "claim")}…</p> : <>
                  <p className="muted">{usable > 0 ? "No article yet." : kids.length > 0
                    ? "No article yet. The pages under it hold no checked claims yet, so there is nothing to write it from."
                    : "No article yet, and no checked claims to write it from."}</p>
                  <button className="primary" disabled={busy || usable === 0} onClick={() =>
                    run(() => api.post(`/topics/${id}/article`), "Writing the article").then(t.reload)}>Write article</button></>}
              </div>
              {kids.length > 0 && (
                <section className="pages-under">
                  <h2>Pages under {d.title}</h2>
                  <ul>{kids.map((c) => (
                    <li key={c.id}>
                      <a href={`#/${ws.id}/wiki/${c.id}`}>{c.title}</a>
                      {c.type_name && <span className="muted small"> · {c.type_name}</span>}
                      {c.pages_under > 0 && <span className="muted small"> · {some(c.pages_under, "page")} under it</span>}
                      {aboutPage(c) && <p className="muted">{aboutPage(c)}</p>}
                    </li>))}</ul>
                </section>)}
            </>
          )}
        </article>

        <aside className="topic-rail">
          {lesson && <FactBox ws={ws.id} d={d} reload={t.reload} />}
          <PageSkills ws={ws.id} topic={d} reload={t.reload} />
          {lesson && <LessonRail ws={ws.id} d={d} />}
          {kids.length > 0 && (art || d.kind === "gap") && (
            <section><h4>Pages under this</h4>
              <ul>{kids.map((c) => <li key={c.id}><a href={`#/${ws.id}/wiki/${c.id}`}>{c.title}</a>
                {c.type_name && <span className="muted small"> · {c.type_name}</span>}</li>)}</ul></section>)}
          {part && (
            <section><h4>In this part</h4>
              <ul className="part-list"><li><a href={`#/${ws.id}/wiki/${part.id}`}>{part.title}</a>
                <ul>{steps.filter((s) => s.parent_id === part.id).map((s) => <li key={s.id}>{s.current ? <span aria-current="page">{s.title}</span>
                  : <a href={`#/${ws.id}/wiki/${s.id}`}>{s.title}</a>}</li>)}</ul></li></ul></section>)}
          {d.related.length > 0 && (
            <section><h4>Related</h4>
              <ul>{d.related.map((c: Row) => <li key={c.id}><a href={`#/${ws.id}/wiki/${c.id}`}>{c.title}</a></li>)}</ul></section>)}
          <ClaimsRail ws={ws.id} topic={d} reload={t.reload} />
        </aside>
      </div>
      {editing && <EditTopic topic={d} onClose={() => setEditing(false)} onSaved={t.reload} />}
    </div>
  );
}

function ClaimsRail({ ws, topic, reload }: { ws: string; topic: Row; reload: () => void }) {
  const { run, busy } = useAction();
  const [adding, setAdding] = useState(false);
  const all = useLoad(() => (adding ? api.get<Row[]>(`/workspaces/${ws}/claims`) : Promise.resolve([])), [ws, adding]);
  const inTopic = new Set(topic.claims.map((c: Row) => c.claim_id));
  return (
    <section>
      <h4>Claims ({topic.claims.length})</h4>
      <ul className="rail-claims">
        {topic.claims.map((c: Row) => (
          <li key={c.claim_id}>
            <a href={`#/${ws}/knowledge/${c.claim_id}`} title={c.statement}>{c.statement}</a>
            <button className="ghost small" title="Remove from this topic" disabled={busy} onClick={() =>
              run(() => api.post(`/topics/${topic.id}/claims`, { claim_id: c.claim_id, remove: true }),
                "Removed from this topic").then(reload)}>×</button>
          </li>))}
      </ul>
      {adding ? (
        <select defaultValue="" onChange={(e) => e.target.value &&
          run(() => api.post(`/topics/${topic.id}/claims`, { claim_id: e.target.value }), "Claim added").then(() => {
            setAdding(false); reload();
          })}>
          <option value="">Choose a claim…</option>
          {(all.data ?? []).filter((c) => !inTopic.has(c.id)).map((c) =>
            <option key={c.id} value={c.id}>{c.statement.slice(0, 110)}</option>)}
        </select>
      ) : <button className="ghost small" onClick={() => setAdding(true)}>+ Add a claim</button>}
    </section>
  );
}

function EditTopic({ topic, onClose, onSaved }: { topic: Row; onClose: () => void; onSaved: () => void }) {
  const enc: Row | undefined = topic.encyclopedia;
  const [title, setTitle] = useState(topic.title);
  const [summary, setSummary] = useState(topic.summary ?? "");
  const [type, setType] = useState<string>(enc?.type.key ?? "");
  const [cats, setCats] = useState<string>((enc?.categories ?? []).join(", "));
  const types = useLoad(() => (enc ? api.get("/page-types") : Promise.resolve(null)), [!!enc]);
  const { run, busy } = useAction();
  const save = () => api.patch(`/topics/${topic.id}`, { title, summary, ...(enc ? {
    type_key: type !== enc.type.key ? type : undefined,
    categories: cats.split(",").map((c) => c.trim()).filter(Boolean) } : {}) });
  return (
    <Modal title={enc ? "Edit page" : "Edit topic"} onClose={onClose}>
      <label className="small muted">Title</label>
      <input value={title} onChange={(e) => setTitle(e.target.value)} />
      <label className="small muted">Summary</label>
      <textarea rows={3} value={summary} onChange={(e) => setSummary(e.target.value)} />
      {enc && <>
        <label className="small muted" htmlFor="page-type">Type</label>
        <select id="page-type" value={type} onChange={(e) => setType(e.target.value)}>
          {(types.data?.types ?? [enc.type]).map((x: Row) => <option key={x.key} value={x.key}>{x.name}{x.extends ? ` (a kind of ${x.extends})` : ""}</option>)}
        </select>
        <p className="small muted">The type decides the fact box fields, the usual sections and which learning blocks the page has.</p>
        <label className="small muted" htmlFor="page-cats">Categories, separated by commas</label>
        <input id="page-cats" value={cats} onChange={(e) => setCats(e.target.value)} placeholder="Wine regions of France" />
      </>}
      <p className="small muted">Your edits are kept: automatic organising won't rename this topic.</p>
      <div className="row right">
        <button className="bad" disabled={busy} onClick={async () => {
          if (!confirm(enc && topic.parent_id ? `Remove the page “${topic.title}”? It becomes a redirect to the page above it, and its claims move there.`
            : `Delete the topic “${topic.title}”? Its claims stay in your knowledge base.`)) return;
          if (await run(() => api.del(`/topics/${topic.id}`), "Topic deleted")) go({ section: "wiki", id: undefined });
        }}>Delete</button>
        <span className="grow" />
        <button onClick={onClose}>Cancel</button>
        <button className="primary" disabled={busy || !title.trim()} onClick={async () => {
          if (await run(save, enc ? "Page saved" : "Topic saved")) {
            onSaved(); onClose();
          }
        }}>Save</button>
      </div>
    </Modal>
  );
}

