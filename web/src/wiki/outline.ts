// The wiki as a book: chapters, their pages, and the pages under those. The API lists pages in reading order.
import type { Row } from "../api";

export type Chapter = { page: Row; pages: Row[]; gaps: Row[]; hue: number };

export const bannerUrl = (id: string) => `/api/banners/${id}.svg`;
/** What a page is about, as plain text: no citation marks (they lead nowhere outside the page), and links to
 *  other pages, written [text](wiki:<id>), shown as their text. */
export const about = (p: Row) => ((p.lede || p.summary || "") as string)
  .replace(/\[([^\]\n]+)\]\(wiki:[0-9a-f-]{36}\)/g, "$1")
  .replace(/\s*\[\d+(?:\s*,\s*\d+)*\]/g, "");
export const chapterColor = (c: Chapter) => `oklch(var(--ray-l) .15 ${c.hue})`;
export const under = (c: Chapter, id: string) => c.pages.filter((p) => p.parent_id === id);
export const learned = (c: Chapter) => c.pages.filter((p) => p.learned).length;
export const minutes = (c: Chapter) => c.pages.reduce((n, p) => n + (p.minutes ?? 0), 0);

/** Chapters in order. A page alone at the top is a chapter too, unless there are many: then they share a list. */
export function bookOf(topics: Row[], gaps: Row[]): { chapters: Chapter[]; loose: Row[]; gaps: Row[] } {
  const all: Chapter[] = [];
  for (const t of topics) {
    if (t.depth === 0) all.push({ page: t, pages: [t], gaps: [], hue: 0 });
    else all[all.length - 1]?.pages.push(t);
  }
  const alone = all.filter((c) => c.pages.length === 1);
  const chapters = alone.length > 2 ? all.filter((c) => c.pages.length > 1) : all;
  chapters.forEach((c, i) => {
    c.hue = Math.round(27 + (chapters.length > 1 ? i / (chapters.length - 1) : 0.9) * 285);
    c.gaps = gaps.filter((g) => g.parent_id === c.page.id);
  });
  const placed = new Set(chapters.flatMap((c) => c.gaps));
  return { chapters, loose: alone.length > 2 ? alone.map((c) => c.page) : [], gaps: gaps.filter((g) => !placed.has(g)) };
}

/** Where to go on in a chapter. */
export function nextIn(c: Chapter): { page: Row; label: string } {
  const page = c.pages.find((p) => !p.learned);
  if (!page) return { page: c.page, label: "Read it again" };
  return { page, label: page === c.page ? (c.pages.length > 1 ? "Read the overview" : "Read it") : `Next: ${page.title}` };
}
export const progress = (c: Chapter) => learned(c) ? `${learned(c)} of ${c.pages.length} learned` : c.pages.length === 1 ? "1 page" : `${c.pages.length} pages`;
