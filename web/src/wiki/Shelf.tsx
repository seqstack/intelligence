import { type CSSProperties, useState } from "react";
import { bannerUrl, type Chapter, chapterColor, learned, nextIn, progress } from "./outline";

/** Every chapter as a book on a shelf, with one of them open. Pointing opens a book; a click picks it, and
    the page shows only its pages. Books only slide: each is as wide as an open one and lies over the one before it.
    The edge of a spine fills as you learn. */
export function Shelf({ ws, chapters, picked, onPick }: { ws: string; chapters: Chapter[]; picked: number; onPick: (id: string) => void }) {
  const [open, setOpen] = useState(() => picked >= 0 ? picked : Math.max(0, chapters.findIndex((c) => c.pages.some((p) => !p.learned))));
  const at = Math.min(open, chapters.length - 1);
  return (
    <div className="shelf" role="group" aria-label="Chapters" onPointerLeave={() => picked >= 0 && setOpen(picked)} style={{ "--n": chapters.length } as CSSProperties}>
      {chapters.map((c, i) => {
        const next = nextIn(c);
        return (
          <div key={c.page.id} className={`book${i === at ? " open" : ""}${i === picked ? " picked" : ""}`} onClick={(e) => {
            if ((e.target as Element).closest("a")) return;
            setOpen(i); onPick(c.page.id);
          }} onPointerEnter={(e) => e.pointerType === "mouse" && setOpen(i)}
            style={{ "--c": chapterColor(c), transform: `translateX(calc(${i} * var(--spine)${i > at ? " + var(--rest)" : ""}))` } as CSSProperties}>
            {c.page.banner_id && <img src={bannerUrl(c.page.banner_id)} alt="" />}
            <button type="button" className="spine" aria-current={i === picked || undefined} onFocus={() => setOpen(i)}>
              <i aria-hidden="true" style={{ height: `${(learned(c) / c.pages.length) * 100}%` }} />
              <span>{c.page.title}</span></button>
            <div className="book-text">
              <p className="book-title">{c.page.title}</p>
              <p className="book-sum">{c.page.summary}</p>
              <p className="book-go"><a href={`#/${ws}/wiki/${next.page.id}`}><span>{next.label}</span> <span className="arrow" aria-hidden="true">→</span></a>
                {i === picked ? <span className="muted">{progress(c)}</span> : c.pages.length > 1 && <button type="button" className="link-button">See its {c.pages.length} pages</button>}</p>
            </div>
          </div>
        );
      })}
    </div>
  );
}
