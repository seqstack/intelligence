import type { CSSProperties, ReactNode } from "react";
import type { Row } from "../api";
import { CreateBanner } from "./CreateBanner";
import { PageItem } from "./Contents";
import { about, bannerUrl, type Chapter, chapterColor, learned, minutes, progress, under } from "./outline";

/** How wide each card is, in sixths of the row. The cards stay in reading order, so rows are filled by widening. */
export function widths(big: boolean[]): number[] {
  if (big.length === 1) return [big[0] ? 6 : 4];
  const out: number[] = [];
  while (out.length < big.length) {
    const [a, b, c] = big.slice(out.length), left = big.length - out.length;
    if (left === 1) out.push(a ? 6 : 2);
    else if (a || b) out.push(...(a && b ? [3, 3] : a ? [4, 2] : [2, 4]));
    else if (left === 2 || c || (left === 4 && !big[big.length - 1])) out.push(3, 3);
    else out.push(2, 2, 2);
  }
  return out;
}

type Props = { ws: string; c: Chapter; at: number; of: number; writing: boolean; research: (g: Row) => ReactNode; reload: () => void; showAll: () => void };

/** The chapter picked on the shelf: every page as a card that says what it is about. */
export function ChapterCards({ ws, c, at, of, writing, research, reload, showAll }: Props) {
  const kids = under(c, c.page.id), pages = kids.length ? kids : [c.page], n = learned(c), mins = minutes(c);
  const span = widths([...pages.map((p) => p !== c.page && under(c, p.id).length > 0), ...c.gaps.map(() => false)]);
  return (
    <section className="chapter-cards" aria-labelledby="picked-h" style={{ "--c": chapterColor(c) } as CSSProperties}>
      <header className="picked-bar">
        <h2 id="picked-h">Chapter {at + 1} of {of}<span className="sr-only">: {c.page.title}</span></h2>
        <div className="chapter-line" aria-hidden="true">{c.pages.map((p, i) => <i key={p.id} className={i < n ? "on" : ""} />)}</div>
        <span>{progress(c)}{mins > 0 && `, ${mins} min`}</span>
        <button type="button" onClick={showAll}>Show all chapters</button>
      </header>
      <ul className="cards" key={c.page.id}>
        {pages.map((p, i) => {
          const sub = p === c.page ? [] : under(c, p.id);
          return (
            <li key={p.id} className="page-card" style={{ "--span": span[i], "--i": i } as CSSProperties}>
              <div className={`page-card-in${p.banner_id ? " art" : ""}`}>
                {p.banner_id && <div className="page-card-art"><img src={bannerUrl(p.banner_id)} alt="" /></div>}
                <div className="page-card-text">
                  <h3><a href={`#/${ws}/wiki/${p.id}`}>{p.title}</a></h3>
                  <p>{about(p)}</p>
                  {sub.length > 0 && <ul className="page-card-sub">{sub.map((s) => <PageItem key={s.id} p={s} ws={ws} writing={writing} research={research} />)}</ul>}
                  <div className="page-card-foot">
                    <span><i className={`dot${p.learned ? " on" : ""}`} aria-hidden="true" />{p.learned ? "Learned" : p.article_status === "stale" ? "Needs an update"
                      : p.article_status ? `${p.minutes ?? "?"} min` : writing ? "Being written" : "Not written yet"}</span>
                    <CreateBanner p={p} reload={reload} />
                  </div>
                </div>
              </div>
            </li>
          );
        })}
        {c.gaps.map((g, i) => (
          <li key={g.id} className="page-card gap" style={{ "--span": span[pages.length + i], "--i": pages.length + i } as CSSProperties}>
            <div className="page-card-in"><div className="page-card-text">
              <h3><a href={`#/${ws}/wiki/${g.id}`}>{g.title}</a></h3>
              <p>{g.gap_reason}</p>
              <div className="page-card-foot"><span><i className="dot gap" aria-hidden="true" />Not covered yet</span>{research(g)}</div>
            </div></div>
          </li>))}
      </ul>
    </section>
  );
}
