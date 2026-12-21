import { type CSSProperties, type ReactNode, useState } from "react";
import type { Row } from "../api";
import { about, bannerUrl, type Chapter, chapterColor, learned, minutes, progress, under } from "./outline";

type Draw = { ws: string; writing: boolean; research: (g: Row) => ReactNode };

/** One chapter: what it is about and how far you are, then its pages in learning order. Pages with pages under them
    have their own banner; the others are text. */
export function ChapterRow({ c, open, ...d }: Draw & { c: Chapter; open: boolean }) {
  const [more, setMore] = useState(open); // phones only: wider screens always show the pages
  const id = c.page.id as string, kids = under(c, id), n = learned(c), mins = minutes(c);
  const groups = kids.filter((k) => under(c, k.id).length), rest = kids.filter((k) => !groups.includes(k));
  const wide = groups.length === 1 && !!groups[0].banner_id; // one group alone: its picture stands beside its pages
  const cols = Math.max(1, 3 - (wide ? 2 : groups.length % 3));
  return (
    <section id={`ch-${id}`} className="chapter" aria-labelledby={`ch-${id}-h`} style={{ "--c": chapterColor(c) } as CSSProperties}>
      <header>
        {c.page.banner_id && <img className="chapter-art" src={bannerUrl(c.page.banner_id)} alt="" loading="lazy" />}
        <h2 id={`ch-${id}-h`}><a href={`#/${d.ws}/wiki/${id}`}>{c.page.title}</a></h2>
        <p>{c.page.summary}</p>
        <div className="chapter-line" aria-hidden="true">{c.pages.map((p, i) => <i key={p.id} className={i < n ? "on" : ""} />)}</div>
        <p className="small">{progress(c)}{mins > 0 && `, ${mins} min`}</p>
        {(kids.length > 0 || c.gaps.length > 0) && <button type="button" className="chapter-more" aria-expanded={more} aria-controls={`ch-${id}-p`} onClick={() => setMore(!more)}>
          {more ? "Hide the pages" : "Show the pages"}</button>}
      </header>
      {kids.length || c.gaps.length ? (
        <div id={`ch-${id}-p`} className={`chapter-pages${more ? "" : " less"}`}>
          {groups.map((g) => (
            <div key={g.id} className={`subpart${wide ? " wide" : ""}`}>
              {g.banner_id && <a className="part-art" href={`#/${d.ws}/wiki/${g.id}`} tabIndex={-1} aria-hidden="true"><img src={bannerUrl(g.banner_id)} alt="" loading="lazy" /></a>}
              <ul><PageItem p={g} {...d}><ul>{under(c, g.id).map((p) => <PageItem key={p.id} p={p} {...d} />)}</ul></PageItem></ul>
            </div>))}
          {rest.length + c.gaps.length > 0 && <ul className="pages" style={{ "--cols": cols } as CSSProperties}>
            {rest.map((p) => <PageItem key={p.id} p={p} {...d} />)}
            {c.gaps.map((g) => <GapItem key={g.id} g={g} {...d} />)}</ul>}
        </div>
      ) : <p className="chapter-lede">{about(c.page) || (d.writing ? "This page is being written." : "This page isn't written yet.")}</p>}
    </section>
  );
}

export function PageItem({ p, ws, writing, children }: Draw & { p: Row; children?: ReactNode }) {
  const note = p.article_status === "stale" ? "needs an update" : p.article_status ? p.minutes && `${p.minutes} min` : writing ? "being written" : "not written yet";
  return (
    <li><a className="page-link" href={`#/${ws}/wiki/${p.id}`}><i className={`dot${p.learned ? " on" : ""}`} aria-hidden="true" />
      {!children && p.banner_id && <img className="page-thumb" src={bannerUrl(p.banner_id)} alt="" loading="lazy" />}
      <span>{p.title}{p.learned && <span className="sr-only">, learned</span>} {note && <small>{note}</small>}</span></a>{children}</li>
  );
}

export function GapItem({ g, ws, research, note = true }: Draw & { g: Row; note?: boolean }) {
  return <li className="gap-item"><i className="dot gap" aria-hidden="true" /><span><a href={`#/${ws}/wiki/${g.id}`} title={g.gap_reason}>{g.title}</a> {note && <small>not covered yet</small>}<br />{research(g)}</span></li>;
}
