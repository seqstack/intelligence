import { Fragment, useEffect, useMemo, useRef, useState, type CSSProperties, type MouseEvent, type ReactNode } from "react";
import DOMPurify from "dompurify";
import { marked } from "marked";
import { api, type Row } from "../api";
import { go } from "../App";
import { Badge, Empty, focusablePre, PageHead, useAction, useLoad, When } from "../ui";
import { FlagTag } from "../challenge";

// --------------------------------------------------------------------------- shared

const esc = (s: string) => s.replace(/&/g, "&amp;").replace(/"/g, "&quot;").replace(/</g, "&lt;");

export function scrollToId(id: string) {
  const el = document.getElementById(id);
  el?.scrollIntoView({ behavior: "smooth", block: id.startsWith("cite-") ? "center" : "start" });
  if (id.startsWith("cite-")) {
    el?.classList.add("flash");
    setTimeout(() => el?.classList.remove("flash"), 1400);
  }
}

const wsOfHash = () => decodeURIComponent(window.location.hash.replace(/^#\/?/, "").split("/")[0] ?? "");

/** Markdown with [n] turned into citation chips that jump to the claim. «n» become example markers. Links the writer
 *  made to other pages, written (wiki:<id>), open them; a "Main article:" line becomes a hatnote, as on Wikipedia. */
export function CitedMarkdown({ text, citations, inline = false, className = "" }:
  { text: string; citations: Row[]; inline?: boolean; className?: string }) {
  const html = useMemo(() => {
    const byN = Object.fromEntries(citations.map((c) => [c.n, c]));
    const ws = encodeURIComponent(wsOfHash());
    const withCites = (text ?? "")
      .replace(/\]\(wiki:([0-9a-f-]{36})\)/g, (_, id) => `](#/${ws}/wiki/${id})`)
      .replace(/\[(\d{1,3})\]/g, (m, n) =>
        byN[n] ? `<sup class="cite${byN[n].flag ? " flagged" : ""}" data-cite="${n}" title="${esc(
          (byN[n].flag ? `You marked this claim ${byN[n].flag.label}: ` : "") + byN[n].statement)}">${n}</sup>` : m)
      .replace(/«(\d{1,2})»/g, (_, n) => `<span class="mark">${n}</span>`);
    const out = inline ? marked.parseInline(withCites, { async: false }) : marked.parse(withCites, { async: false });
    return focusablePre(DOMPurify.sanitize(out as string)).replace(/<p>Main article: /g, '<p class="hatnote">Main article: ');
  }, [text, citations, inline]);
  const onClick = (e: MouseEvent) => {
    const n = (e.target as HTMLElement).closest("[data-cite]")?.getAttribute("data-cite");
    if (n) scrollToId(`cite-${n}`);
  };
  const Tag = inline ? "span" : "div";
  return <Tag className={`${inline ? "md-inline" : "md"} ${className}`} onClick={onClick} dangerouslySetInnerHTML={{ __html: html }} />;
}

const LEVEL: Record<string, string> = { basics: "Basics", core: "Core", advanced: "Advanced" };

// --------------------------------------------------------------------------- learning path

/** The whole path as one line that stays under the top bar. Each topic is a segment: it takes its colour once
 *  learned, and the one you are on fills as you read (a scroll timeline in style.css). The list opens on demand. */
export function PathLine({ ws, path }: { ws: string; path: Row }) {
  const steps: Row[] = path.steps;
  const at = steps.findIndex((s) => s.current);
  const next = nextInPath(path);
  const [open, setOpen] = useState(false);
  const [room, setRoom] = useState(0);  // height under the bar, so the list never runs off the screen
  const [tip, setTip] = useState<{ i: number; x: number } | null>(null);
  const root = useRef<HTMLElement>(null), button = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (!open) return;
    const out = (e: PointerEvent) => { if (!root.current?.contains(e.target as Node)) setOpen(false); };
    document.addEventListener("pointerdown", out);
    return () => document.removeEventListener("pointerdown", out);
  }, [open]);
  const hue = (i: number) => ({ "--h": Math.round(20 + (i / steps.length) * 310) }) as CSSProperties;
  const meta = (s: Row) => [s.level && (LEVEL[s.level] ?? s.level), s.minutes && `${s.minutes} min`].filter(Boolean).join(" · ");
  const state = (s: Row) => `${s.current ? "current" : ""}${s.learned ? " done" : ""}`;
  const todo = steps.filter((s) => !s.learned);
  const left = todo.every((s) => s.minutes) ? todo.reduce((n, s) => n + s.minutes, 0) : 0;
  const time = left >= 60 ? `${Math.floor(left / 60)} h${left % 60 ? ` ${left % 60} min` : ""}` : `${left} min`;
  const show = () => { setRoom(Math.round(innerHeight - root.current!.getBoundingClientRect().bottom)); setTip(null); setOpen(true); };
  const point = (i: number, el: HTMLElement) => {
    const line = el.parentElement!.getBoundingClientRect(), seg = el.getBoundingClientRect();
    setTip({ i, x: ((seg.left + seg.width / 2 - line.left) / line.width) * 100 });
  };
  return (
    <nav className="path" ref={root} aria-label={`Learning path: ${path.title}`}
      onBlur={(e) => { if (e.relatedTarget && !root.current?.contains(e.relatedTarget as Node)) setOpen(false); }}
      onKeyDown={(e) => { if (e.key === "Escape" && open) { setOpen(false); button.current?.focus(); } }}>
      <button type="button" ref={button} className="path-open" aria-expanded={open}
        aria-label={`Learning path: ${at + 1} of ${steps.length}`} onClick={() => (open ? setOpen(false) : show())}>
        <span><span className="path-word">Learning path </span><b>{at + 1} of {steps.length}</b></span>
        <svg aria-hidden="true" width="10" height="10" viewBox="0 0 10 10" fill="none" stroke="currentColor" strokeWidth="1.6"><path d="m2 3.5 3 3 3-3" /></svg>
      </button>
      {open && (
        <div className="path-all" style={{ "--room": `${room}px` } as CSSProperties}>
          <p><b>{path.title}</b> <span className="muted">{path.learned} of {steps.length} learned{left > 0 && `, about ${time} of reading left`}</span></p>
          <ol>
            {steps.map((s, i) => {
              const row = <><span className="n" aria-hidden="true">{s.learned ? "✓" : i + 1}</span>
                <span className="t">{s.title}</span><span className="m">{s.current ? "You are here" : meta(s)}</span>
                {s.learned && <span className="sr-only">, learned</span>}</>;
              return <li key={s.id} className={state(s)} style={hue(i)}>
                {s.current ? <span aria-current="page">{row}</span> : <a href={`#/${ws}/wiki/${s.id}`}>{row}</a>}</li>;
            })}
          </ol>
        </div>
      )}
      {/* For the pointer only: the list above has the same links for the keyboard, a screen reader and touch. */}
      <div className="path-line" aria-hidden="true" style={{ "--here": 1 + steps.length * .15 } as CSSProperties} onPointerLeave={() => setTip(null)}
        onClickCapture={(e) => { if (matchMedia("(pointer: coarse)").matches) { e.preventDefault(); show(); } }}>
        {steps.map((s, i) => (
          <a key={s.id} tabIndex={-1} draggable={false} href={`#/${ws}/wiki/${s.id}`} className={state(s)} style={hue(i)}
            onPointerEnter={(e) => e.pointerType === "mouse" && point(i, e.currentTarget)}><i /></a>))}
        {tip && !open && (
          <span className="path-tip" style={{ left: `${tip.x}%`, translate: `-${tip.x}% 0` }}>
            <b>{tip.i + 1}. {steps[tip.i].title}</b>
            <span>{[steps[tip.i].current && "You are here", steps[tip.i].learned && "Learned", meta(steps[tip.i])].filter(Boolean).join(" · ")}</span>
          </span>)}
      </div>
      {next && <a className="path-next" href={`#/${ws}/wiki/${next.id}`} aria-label={`Next: ${next.title}`}>
        <span className="path-word">Next: {next.title}</span> <span className="arrow" aria-hidden="true">→</span></a>}
    </nav>
  );
}

export function nextInPath(path: Row | null | undefined): Row | undefined {
  if (!path) return undefined;
  const i = path.steps.findIndex((s: Row) => s.current);
  return path.steps.slice(i + 1).find((s: Row) => !s.learned) ?? path.steps[i + 1];
}

// --------------------------------------------------------------------------- lesson chips and body

export function LessonChips({ ws, d }: { ws: string; d: Row }) {
  const l = d.article.lesson;
  return (
    <div className="lesson-chips">
      {l.type_name && <span className="lchip type">{l.type_name}</span>}
      {l.level && <span className="lchip accent">{LEVEL[l.level] ?? l.level}</span>}
      {l.minutes && <span className="lchip">About {l.minutes} min</span>}
      <span className="lchip">Built on {d.article.citations.length} verified {d.article.citations.length === 1 ? "claim" : "claims"}</span>
      {d.prerequisites.map((p: Row) => (
        <span key={p.id} className="lchip">Before this: <a href={`#/${ws}/wiki/${p.id}`}>{p.title}</a>{p.learned && " ✓"}</span>
      ))}
      {d.learned_at && <span className="lchip good">✓ Learned <When at={d.learned_at} /></span>}
    </div>
  );
}

const SECTIONS: [string, string, (l: Row, d: Row) => boolean][] = [
  ["l-goals", "After this lesson you can", (l) => l.goals?.length > 0],
  ["l-idea", "The idea in one minute", (l) => !!l.idea_md],
  ["l-depth", "In depth", () => true],
  ["l-example", "Worked example", (l) => !!l.example],
  ["l-mistakes", "Common mistakes", (l) => l.mistakes?.length > 0],
  ["l-check", "Check yourself", (l) => l.questions?.length > 0],
  ["l-unknown", "What we don't know yet", (_, d) => d.article.open_questions?.length > 0],
];

export function LessonBody({ ws, d, reload }: { ws: string; d: Row; reload: () => void }) {
  const art = d.article;
  const l = art.lesson;
  const cites: Row[] = art.citations;
  if (l.v === 2) return <EncyclopediaBody ws={ws} d={d} reload={reload} />;
  return (
    <>
      <AboutLesson check={l.check} />

      {l.disputes?.length > 0 && (
        <section id="l-disputes" className="card lesson-disputes" aria-label="Sources disagree">
          <h2><span className="pill warn">Sources disagree</span></h2>
          <ul>{l.disputes.map((x: string) => <li key={x}><CitedMarkdown text={x} citations={cites} inline /></li>)}</ul>
        </section>
      )}

      {l.goals?.length > 0 && (
        <section id="l-goals" className="card lesson-goals">
          <h2>After this lesson you can</h2>
          <ul>{l.goals.map((g: string) => <li key={g}><CitedMarkdown text={g} citations={[]} inline /></li>)}</ul>
        </section>
      )}

      {l.idea_md && (
        <section id="l-idea" className="lesson-section">
          <h2>The idea in one minute</h2>
          <CitedMarkdown text={l.idea_md} citations={cites} className="article-body" />
        </section>
      )}

      <section id="l-depth" className="lesson-section">
        <h2>In depth</h2>
        <CitedMarkdown text={art.body_md} citations={cites} className="article-body depth" />
      </section>

      {l.example && <Example ex={l.example} cites={cites} />}

      {l.mistakes?.length > 0 && (
        <section id="l-mistakes" className="lesson-section">
          <h2>Common mistakes</h2>
          <p className="muted section-sub">Each of these quietly makes things go wrong.</p>
          <div className="mistake-grid">
            {l.mistakes.map((m: Row) => (
              <div key={m.title} className="card mistake">
                <h3>{m.title}</h3>
                <CitedMarkdown text={m.why_md} citations={cites} className="why" />
                {m.fix && <div className="fix"><b>Fix</b> <CitedMarkdown text={m.fix} citations={cites} inline /></div>}
              </div>
            ))}
          </div>
        </section>
      )}

      {l.questions?.length > 0 && <CheckYourself topic={d.id} questions={l.questions} cites={cites} learned={!!d.learned_at} />}

      {art.open_questions?.length > 0 && <Unknowns ws={ws} d={d} reload={reload} />}
    </>
  );
}

/** A checked sentence without the writer's own marks: "EXAMPLE NOTE 6:" in front, [4][13] behind. */
const plain = (t: string) => (t ?? "").replace(/^[A-Z][A-Z ]{3,}\d*: /, "").replace(/\s*\[\d{1,3}\]/g, "").replace(/«\d{1,2}»\s*/g, "");

/** One quiet line above the lesson: how its fact check went, and how to read it for whoever asks. */
function AboutLesson({ check }: { check?: Row }) {
  const [open, setOpen] = useState<"check" | "help" | null>(null);
  const toggle = (k: "check" | "help") => setOpen(open === k ? null : k);
  const checked = check?.status === "checked";
  const fixed: Row[] = (checked && check.fixed) || [], left: Row[] = (checked && check.unresolved) || [];
  const result = [fixed.length > 0 && `${fixed.length} ${fixed.length === 1 ? "sentence" : "sentences"} corrected`,
    left.length > 0 && `${left.length} still to fix`].filter(Boolean).join(", ");
  return (
    <div className="about-lesson">
      <div className="about-line">
        {!check ? <span>Not fact-checked yet. Rewrite the page to check it.</span>
          : !checked ? <span className="warn-text">Not fact-checked: {check.reason}</span>
            : !result ? <span><span className="tick" aria-hidden="true">✓</span> Fact-checked, every sentence matches its claims</span>
              : <span className={left.length ? "warn-text" : ""}>{!left.length && <span className="tick" aria-hidden="true">✓ </span>}Fact-checked,{" "}
                <button type="button" className="link-button" aria-expanded={open === "check"} onClick={() => toggle("check")}>{result}</button></span>}
        <button type="button" className="link-button" aria-expanded={open === "help"} onClick={() => toggle("help")}>How to read this</button>
      </div>
      {open === "help" && (
        <div className="about-more">
          <p>A number like <sup className="cite sample">1</sup> marks a verified fact. Point at it to see the claim, or click to jump to it and its sources.
            Text without a number is Claude explaining those facts.</p>
          <p>Select any sentence to ask about it, dig deeper, or say it's wrong.</p>
        </div>)}
      {open === "check" && (
        <ul className="about-more">
          {[...left.map((x): Row => ({ ...x, open: true })), ...fixed].map((x, i) => (
            <li key={i}>
              <span className={x.open ? "k warn-text" : "k"}>{x.open ? "To fix" : "Was"}</span><span className={x.open ? "" : "was"}>{plain(x.quote)}</span>
              {!x.open && <><span className="k">Now</span><span>{x.replacement ? plain(x.replacement) : "Removed"}</span></>}
              <span className="why">{x.explanation}</span>
            </li>))}
        </ul>)}
    </div>
  );
}

const EXAMPLE_TITLE: Record<string, string> = { worked: "Worked example", case: "Case in point", try: "Try it", compare: "Compare" };

function Example({ ex, cites }: { ex: Row; cites: Row[] }) {
  const parts = (ex.content as string).split(/(«\d{1,2}»)/);
  return (
    <section id="l-example" className="lesson-section">
      <h2>{EXAMPLE_TITLE[ex.kind] ?? "Worked example"}{ex.title && ex.title !== EXAMPLE_TITLE[ex.kind] && <span className="muted">: {ex.title}</span>}</h2>
      {ex.intro_md && <CitedMarkdown text={ex.intro_md} citations={cites} className="section-sub" />}
      <div className={`example ${ex.format}`}>
        {ex.format === "code" ? (
          <pre className="example-code" tabIndex={0} aria-label={`${ex.language || "Code"} example`}><code>
            {parts.map((p, i) => {
              const m = /^«(\d{1,2})»$/.exec(p);
              return m ? <span key={i} className="mark">{m[1]}</span> : <Fragment key={i}>{p}</Fragment>;
            })}
          </code></pre>
        ) : <CitedMarkdown text={ex.content} citations={cites} className="example-text" />}
        {ex.notes?.length > 0 && (
          <ol className="example-notes">
            {ex.notes.map((n: string, i: number) => (
              <li key={i}><span className="mark" aria-hidden="true">{i + 1}</span>
                <CitedMarkdown text={n} citations={cites} inline /></li>))}
          </ol>
        )}
      </div>
      {ex.try_it_md && (
        <div className="try-it"><b>Try it in your head:</b>{" "}
          <CitedMarkdown text={ex.try_it_md} citations={cites} inline />{" "}
          <button className="link-button" onClick={() => scrollToId("l-check")}>Check yourself</button></div>
      )}
    </section>
  );
}

function CheckYourself({ topic, questions, cites, learned }:
  { topic: string; questions: Row[]; cites: Row[]; learned: boolean }) {
  const [shown, setShown] = useState<Record<number, boolean>>({});
  const [rated, setRated] = useState<Record<number, string>>(() =>
    Object.fromEntries(questions.map((q, i) => [i, q.last_result]).filter(([, r]) => r)));
  const { run } = useAction();
  const got = Object.values(rated).filter((r) => r === "got").length;
  const rate = (i: number, result: string) =>
    run(() => api.post(`/topics/${topic}/recall`, { index: i, result }),
      result === "got" ? "Nice. It comes back in a few days to make it stick" : "It comes back tomorrow")
      .then((r) => r && setRated({ ...rated, [i]: result }));
  return (
    <section id="l-check" className="lesson-section">
      <div className="row baseline">
        <h2 className="grow">Check yourself</h2>
        <span className="small muted">{Object.keys(rated).length ? `${got} of ${questions.length} recalled` : `${questions.length} ${questions.length === 1 ? "question" : "questions"}`}</span>
      </div>
      <p className="muted section-sub">Answer in your head first, then reveal. Answers you mark come back for review
        {learned ? "" : " (and all of them do once you mark the lesson learned)"}, sooner if you missed them.</p>
      <div className="questions">
        {questions.map((q, i) => (
          <div key={q.q} className="card question">
            <span className="qnum" aria-hidden="true">{i + 1}</span>
            <div className="grow">
              <div className="qtext"><CitedMarkdown text={q.q} citations={[]} inline /></div>
              {!shown[i] && !rated[i] ? (
                <button className="small" onClick={() => setShown({ ...shown, [i]: true })}>Show answer</button>
              ) : (
                <>
                  <div className="recall-answer"><CitedMarkdown text={q.answer} citations={[]} inline />{" "}
                    {q.claims?.map((n: number) => <sup key={n} className="cite" title={cites[n - 1]?.statement}
                      onClick={() => scrollToId(`cite-${n}`)}>{n}</sup>)}</div>
                  <div className="row rate">
                    <button className={`small${rated[i] === "got" ? " on-good" : ""}`} aria-pressed={rated[i] === "got"}
                      onClick={() => rate(i, "got")}>Got it</button>
                    <button className={`small${rated[i] === "not" ? " on-warn" : ""}`} aria-pressed={rated[i] === "not"}
                      onClick={() => rate(i, "not")}>Not yet</button>
                  </div>
                </>
              )}
            </div>
          </div>
        ))}
      </div>
    </section>
  );
}

/** Research for one question of a page: its state once started, else a button that starts it. */
function ResearchFor({ ws, d, q, reload, label = "Research this" }: { ws: string; d: Row; q: string; reload: () => void; label?: string }) {
  const { run, busy } = useAction();
  const r: Row | undefined = (d.research ?? []).find((x: Row) => x.question === q);
  if (r && ["queued", "running", "paused"].includes(r.status))
    return <span className="small muted"><span className="pulse" /> Research {r.status === "queued" ? "queued" : "running"} · started <When at={r.created_at} /></span>;
  if (r && r.pending > 0)
    return <a className="small" href={`#/${ws}/studio/${r.id}`}>{r.pending} {r.pending === 1 ? "finding" : "findings"} to review</a>;
  if (r && r.status === "completed")
    return <a className="small muted" href={`#/${ws}/studio/${r.id}`}>Researched · see results</a>;
  return <button className="small accent-outline" disabled={busy} onClick={() =>
    run(() => api.post(`/topics/${d.id}/research`, { question: q }), "Research queued").then(reload)}>
    {r?.status === "failed" ? "Try again" : label}</button>;
}

function Unknowns({ ws, d, reload, questions, id = "l-unknown", title = "What we don't know yet", sub }:
  { ws: string; d: Row; reload: () => void; questions?: string[]; id?: string; title?: string; sub?: ReactNode }) {
  return (
    <section id={id} className="lesson-section">
      <h2>{title}</h2>
      <p className="muted section-sub">{sub ?? <>The lesson needed these answers, but no verified claim covers them yet. Research
        one, accept what it finds, and the lesson is rewritten to include it.</>}</p>
      <div className="unknowns">
        {(questions ?? d.article.open_questions).map((q: string) => (
          <div key={q} className="unknown">
            <span className="grow"><span className="unverified">{q}</span></span>
            <ResearchFor ws={ws} d={d} q={q} reload={reload} />
          </div>))}
      </div>
    </section>
  );
}

// --------------------------------------------------------------------------- encyclopedia pages (lesson v2)

const sectionId = (h: string) => "s-" + h.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");

/** The article's "## Heading" sections, in order, with any text before the first heading as the introduction. */
function splitSections(md: string): { heading: string; body: string }[] {
  const out: { heading: string; body: string }[] = [];
  const parts = (md ?? "").split(/^## +(.+)$/m);
  if (parts[0].trim()) out.push({ heading: "", body: parts[0].trim() });
  for (let i = 1; i < parts.length; i += 2) out.push({ heading: parts[i].trim(), body: (parts[i + 1] ?? "").trim() });
  return out;
}

/** A section's top-level markdown blocks: split at blank lines, never inside a code fence. */
function mdBlocks(md: string): string[] {
  const out: string[] = [];
  let cur: string[] = [], fence = false;
  for (const line of md.split("\n")) {
    if (/^\s*(```|~~~)/.test(line)) fence = !fence;
    if (!fence && !line.trim()) { if (cur.length) out.push(cur.join("\n")); cur = []; }
    else cur.push(line);
  }
  if (cur.length) out.push(cur.join("\n"));
  return out;
}

const isProse = (b: string) => !/^\s*(Main article:|[-*+] |\d+[.)] |\||>|#|```|~~~|<)/.test(b);
const citesIn = (t: string) => new Set(t.match(/\[\d{1,3}\]/g) ?? []);
const wordsIn = (t: string) => new Set(t.toLowerCase().match(/[a-z]{5,}/g) ?? []);
const overlap = (a: Set<string>, b: Set<string>) => [...a].filter((x) => b.has(x)).length;

/** The paragraph a misconception or pitfall is about: the one sharing most citations with it, then most words. */
function anchorOf(blocks: string[], about: string): number {
  const c = citesIn(about), w = wordsIn(about);
  let best = blocks.findIndex(isProse), top = 0;
  blocks.forEach((b, i) => {
    const score = isProse(b) ? overlap(citesIn(b), c) * 100 + overlap(wordsIn(b), w) : 0;
    if (score > top) { best = i; top = score; }
  });
  return Math.max(best, 0);
}

const wordCount = (t: string) => (t.match(/\S+/g) ?? []).length;

/** Whether the prose from block i up to the next table, list or heading is long enough for callouts of
 *  this many words to float beside it. Rough heights in px: prose ~2.9 a word in the wide column,
 *  a 272px callout ~3.3 a word plus ~70 for its labels and padding; a little overhang is fine. */
function roomBeside(blocks: string[], i: number, calloutWords: number[]): boolean {
  let words = 0;
  for (let j = i; j < blocks.length && isProse(blocks[j]); j++) words += wordCount(blocks[j]);
  const need = calloutWords.reduce((sum, w) => sum + w * 3.3 + 70, 0);
  return words * 2.9 >= need * 0.75;
}

/** A section's text with each callout next to the paragraph it is about. Floated beside it when there
 *  is enough text to wrap round; otherwise a row of cards straight after it, so no gap opens up. */
function SectionFlow({ body, myths, pits, cites }: { body: string; myths: Row[]; pits: Row[]; cites: Row[] }) {
  const blocks = mdBlocks(body);
  const groups = new Map<number, { nodes: ReactNode[]; words: number[] }>();
  const put = (about: string, n: ReactNode) => {
    const i = anchorOf(blocks, about), g = groups.get(i) ?? { nodes: [], words: [] };
    g.nodes.push(n); g.words.push(wordCount(about)); groups.set(i, g);
  };
  for (const m of myths) put(`${m.belief} ${m.fact_md} ${m.why ?? ""}`, <Myth key={m.belief} m={m} cites={cites} />);
  for (const p of pits) put(`${p.pitfall} ${p.instead_md}`, <Pitfall key={p.pitfall} p={p} cites={cites} />);
  // Callouts go before block k: floated ones at their own paragraph, a row just after it.
  const before = new Map<number, ReactNode[]>();
  for (const [i, g] of [...groups].sort((a, b) => a[0] - b[0])) {
    const beside = roomBeside(blocks, i, g.words), k = beside ? i : i + 1;
    before.set(k, [...(before.get(k) ?? []),
      <div key={`${beside ? "b" : "a"}${i}`} className={`callouts ${beside ? "beside" : "after"}`}>{g.nodes}</div>]);
  }
  const parts: { start: number; text: string }[] = [];
  blocks.forEach((b, i) => {
    if (i === 0 || before.has(i)) parts.push({ start: i, text: b });
    else parts[parts.length - 1].text += "\n\n" + b;
  });
  return (
    <div className="enc-flow">
      {parts.map((p) => (
        <Fragment key={p.start}>
          {before.get(p.start)}
          <CitedMarkdown text={p.text} citations={cites} className="article-body" />
        </Fragment>))}
      {before.get(blocks.length)}
    </div>
  );
}

function Myth({ m, cites }: { m: Row; cites: Row[] }) {
  return (
    <aside className="callout myth" aria-label="A common misconception">
      <span className="callout-k">Often believed</span>
      <p className="belief">{m.belief}</p>
      <span className="callout-k fact">What the claims say</span>
      <CitedMarkdown text={m.fact_md} citations={cites} className="callout-fact" />
      {m.why && <p className="small muted">Why people think so: {m.why}</p>}
    </aside>
  );
}

function Pitfall({ p, cites }: { p: Row; cites: Row[] }) {
  return (
    <aside className="callout pitfall" aria-label="A pitfall">
      <span className="callout-k">Pitfall</span>
      <p className="belief">{p.pitfall}</p>
      <span className="callout-k fact">Instead</span>
      <CitedMarkdown text={p.instead_md} citations={cites} className="callout-fact" />
    </aside>
  );
}

function EncyclopediaBody({ ws, d, reload }: { ws: string; d: Row; reload: () => void }) {
  const art = d.article, l = art.lesson, cites: Row[] = art.citations, enc: Row = d.encyclopedia ?? {};
  const sections = splitSections(art.body_md);
  const heads = new Set(sections.map((s) => s.heading));
  const myths: Row[] = l.misconceptions ?? [], pits: Row[] = l.pitfalls ?? [];
  const looseMyths = myths.filter((m) => !heads.has(m.section)), loosePits = pits.filter((p) => !heads.has(p.section));
  const unchecked = (l.not_yet_checked ?? []).filter((x: Row) => !x.field).map((x: Row) => x.question);
  const seeAlso: Row[] = [...(enc.see_also ?? [])];
  for (const s of l.see_also ?? []) if (!seeAlso.some((x) => x.id === s.id)) seeAlso.push(s);
  return (
    <>
      <AboutLesson check={l.check} />
      {l.disputes?.length > 0 && (
        <section id="l-disputes" className="card lesson-disputes" aria-label="Sources disagree">
          <h2><span className="pill warn">Sources disagree</span></h2>
          <ul>{l.disputes.map((x: string) => <li key={x}><CitedMarkdown text={x} citations={cites} inline /></li>)}</ul>
        </section>
      )}
      {l.idea_md && (
        <section id="l-idea" className="lesson-section">
          <h2>The idea in one minute</h2>
          <CitedMarkdown text={l.idea_md} citations={cites} className="article-body" />
        </section>
      )}
      {sections.map((s) => {
        const ms = myths.filter((m) => m.section === s.heading && s.heading), ps = pits.filter((p) => p.section === s.heading && s.heading);
        return (
          <section key={s.heading || "intro"} id={s.heading ? sectionId(s.heading) : "l-intro"} className="lesson-section enc-section">
            {s.heading && <h2>{s.heading}</h2>}
            {ms.length + ps.length > 0 ? <SectionFlow body={s.body} myths={ms} pits={ps} cites={cites} />
              : <CitedMarkdown text={s.body} citations={cites} className="article-body" />}
          </section>);
      })}
      {l.example && <Example ex={l.example} cites={cites} />}
      {looseMyths.length > 0 && (
        <section id="l-myths" className="lesson-section"><h2>Misconceptions</h2>
          <div className="callout-grid">{looseMyths.map((m) => <Myth key={m.belief} m={m} cites={cites} />)}</div></section>)}
      {loosePits.length > 0 && (
        <section id="l-pitfalls" className="lesson-section"><h2>Pitfalls</h2>
          <div className="callout-grid">{loosePits.map((p) => <Pitfall key={p.pitfall} p={p} cites={cites} />)}</div></section>)}
      {l.questions?.length > 0 && <CheckYourself topic={d.id} questions={l.questions} cites={cites} learned={!!d.learned_at} />}
      {l.open_questions?.length > 0 && <Unknowns ws={ws} d={d} reload={reload} questions={l.open_questions} id="l-open"
        title="Open questions" sub="Questions the field itself hasn't settled. Research can still show where things stand." />}
      {unchecked.length > 0 && <Unknowns ws={ws} d={d} reload={reload} questions={unchecked} id="l-unknown" title="Not yet checked"
        sub="What a reader would expect here that no verified claim covers yet. Research one, and what passes verification is added to this page." />}
      {seeAlso.length > 0 && (
        <section id="l-see" className="lesson-section see-also"><h2>See also</h2>
          <ul>{seeAlso.map((x) => <li key={x.id}><a href={`#/${ws}/wiki/${x.id}`}>{x.title}</a>
            {x.type_name && <span className="muted small"> · {x.type_name}</span>}</li>)}</ul></section>)}
      {enc.categories?.length > 0 && (
        <p className="categories small"><span className="muted">Categories:</span> {enc.categories.map((c: string, i: number) =>
          <Fragment key={c}>{i > 0 && <span className="muted"> · </span>}<span>{c}</span></Fragment>)}</p>)}
    </>
  );
}

/** The fact box at the top of the rail, as on Wikipedia: the type's fields with their cited values, and the fields
 *  no claim gives yet, each with a way to research it. */
export function FactBox({ ws, d, reload }: { ws: string; d: Row; reload: () => void }) {
  const l = d.article?.lesson, enc: Row = d.encyclopedia ?? {};
  if (!l || l.v !== 2) return null;
  const fields: string[] = enc.type?.infobox ?? l.infobox.map((f: Row) => f.field);
  if (!fields.length) return null;
  const val: Record<string, Row> = Object.fromEntries(l.infobox.map((f: Row) => [f.field, f]));
  const open: Record<string, string> = Object.fromEntries((l.not_yet_checked ?? []).filter((x: Row) => x.field).map((x: Row) => [x.field, x.question]));
  return (
    <section className="rail-card fact-box" aria-label={`Fact box: ${d.title}`}>
      <h4>{d.title}</h4>
      <p className="small muted fact-type">{l.type_name}</p>
      <dl>
        {fields.map((f) => (
          <Fragment key={f}>
            <dt>{f}</dt>
            <dd>{val[f] ? <CitedMarkdown text={val[f].value_md} citations={d.article.citations} inline />
              : <span className="not-checked"><span className="muted">Not yet checked</span>
                {open[f] && <ResearchFor ws={ws} d={d} q={open[f]} reload={reload} label="Research" />}</span>}</dd>
          </Fragment>))}
      </dl>
    </section>
  );
}

export function FinishBar({ ws, d, reload }: { ws: string; d: Row; reload: () => void }) {
  const { run, busy } = useAction();
  const next = nextInPath(d.path);
  const learned = !!d.learned_at;
  return (
    <section className="card finish-bar">
      <div className="grow">
        <b>{learned ? "Marked as learned" : "Finished the lesson?"}</b>
        <div className="small muted">{learned
          ? "Its questions come back for review: in 3 days, then a week, then a month."
          : "Mark it learned and its questions come back for review over the next weeks."}</div>
      </div>
      <button className={learned ? "on-good" : ""} aria-pressed={learned} disabled={busy} onClick={() =>
        run(() => api.post(`/topics/${d.id}/learned`, { learned: !learned }),
          learned ? "No longer marked as learned" : "Marked as learned").then(reload)}>
        {learned ? "✓ Learned" : "Mark as learned"}</button>
      {next && <a className="button primary" href={`#/${ws}/wiki/${next.id}`}>Next: {next.title} →</a>}
    </section>
  );
}

// --------------------------------------------------------------------------- rail

function v2Sections(l: Row, d: Row): [string, string][] {
  const heads = splitSections(d.article.body_md).filter((s) => s.heading);
  const headSet = new Set(heads.map((s) => s.heading));
  return [
    ...(l.idea_md ? [["l-idea", "The idea in one minute"] as [string, string]] : []),
    ...heads.map((s): [string, string] => [sectionId(s.heading), s.heading]),
    ...(l.example ? [["l-example", EXAMPLE_TITLE[l.example.kind] ?? "Example"] as [string, string]] : []),
    ...((l.misconceptions ?? []).some((m: Row) => !headSet.has(m.section)) ? [["l-myths", "Misconceptions"] as [string, string]] : []),
    ...((l.pitfalls ?? []).some((p: Row) => !headSet.has(p.section)) ? [["l-pitfalls", "Pitfalls"] as [string, string]] : []),
    ...(l.questions?.length ? [["l-check", "Check yourself"] as [string, string]] : []),
    ...(l.open_questions?.length ? [["l-open", "Open questions"] as [string, string]] : []),
    ...((l.not_yet_checked ?? []).some((x: Row) => !x.field) ? [["l-unknown", "Not yet checked"] as [string, string]] : []),
  ];
}

export function LessonRail({ ws, d }: { ws: string; d: Row }) {
  const l = d.article.lesson;
  const recall = d.recall ?? {};
  const toc: [string, string][] = l.v === 2 ? v2Sections(l, d) : SECTIONS.filter(([, , show]) => show(l, d)).map(([id, label]) => [id, label]);
  return (
    <>
      <nav aria-label="On this page" className="rail-card">
        <h4>On this page</h4>
        <ul className="toc">
          {toc.map(([id, label]) => (
            <li key={id}><button className="link-button" onClick={() => scrollToId(id)}>{label}</button></li>))}
          {l.cheatsheet?.length > 0 && <li><button className="link-button" onClick={() => scrollToId("l-ref")}>Reference card</button></li>}
        </ul>
      </nav>
      {l.cheatsheet?.length > 0 && (
        <section id="l-ref" className="rail-card">
          <h4>Reference card</h4>
          {l.cheatsheet.map((g: Row) => (
            <div key={g.label} className="ref-group"><b>{g.label}</b>
              <ul>{g.items.map((it: string) => <li key={it}><CitedMarkdown text={it} citations={[]} inline /></li>)}</ul></div>))}
        </section>
      )}
      <section className="rail-card claims-behind">
        <h4>The claims behind this lesson</h4>
        <ol>
          {d.article.citations.map((c: Row) => (
            <li key={c.n} id={`cite-${c.n}`}>
              <a href={`#/${ws}/knowledge/${c.claim_id}`} className="stmt">{c.statement}</a>
              <div className="small">
                {c.flag && <><FlagTag flag={c.flag} />{" "}</>}
                {c.confidence && <span className={`conf ${c.confidence}`}>{c.confidence[0].toUpperCase() + c.confidence.slice(1)} confidence</span>}
                {c.changed && <> <Badge tone="warn">changed since</Badge></>}
                {c.status === "provisional" && <> <Badge tone="warn">provisional</Badge></>}
              </div>
              {(c.sources ?? []).length > 0 && <div className="small muted">{c.sources.map((s: Row, i: number) => (
                <span key={i}>{i > 0 && " · "}<a href={s.url} target="_blank" rel="noreferrer">{s.domain}</a>
                  {s.relation === "challenges" && " (challenges)"}</span>))}</div>}
            </li>))}
        </ol>
      </section>
      <section className="rail-card">
        <h4>Your review queue</h4>
        <p className="small">{recall.due > 0 ? <>{recall.due} {recall.due === 1 ? "question is" : "questions are"} due now.</>
          : recall.total > 0 ? <>Nothing due{recall.next_at && <>; next <When at={recall.next_at} /></>}.</>
            : "Mark lessons learned or rate questions and they come back here for review."}</p>
        {recall.due > 0 && <a className="button small" href={`#/${ws}/wiki/review`}>Review now</a>}
      </section>
    </>
  );
}

// --------------------------------------------------------------------------- review queue

export function ReviewQueue({ ws }: { ws: string }) {
  const q = useLoad(() => api.get(`/workspaces/${ws}/recall`), [ws]);
  const { run, busy } = useAction();
  const [i, setI] = useState(0);
  const [show, setShow] = useState(false);
  const [tally, setTally] = useState({ got: 0, not: 0 });
  const items: Row[] = q.data?.items ?? [];
  const it = items[i];
  const rate = async (result: "got" | "not") => {
    if (await run(() => api.post(`/recall/${it.id}`, { result }))) {
      setTally({ ...tally, [result]: tally[result] + 1 });
      setShow(false);
      setI(i + 1);
    }
  };
  return (
    <div className="page narrow wiki">
      <nav className="crumbs small"><a href={`#/${ws}/wiki`}>Wiki</a> › <span className="muted">Review</span></nav>
      <PageHead title="Review" sub="Questions from lessons you've learned, spaced out so they stick. Answer in your head, then check." />
      {!q.data ? <Empty>Loading…</Empty> : items.length === 0 ? (
        <Empty>Nothing to review right now.{q.data.next_at && <> Next question <When at={q.data.next_at} />.</>}
          {q.data.total === 0 && " Mark a lesson learned to start."}</Empty>
      ) : !it ? (
        <div className="card review-done">
          <h2>Done for now</h2>
          <p>You recalled {tally.got} of {tally.got + tally.not}. {tally.not > 0 && "The ones you missed come back tomorrow."}</p>
          <button onClick={() => go({ section: "wiki", id: undefined })}>Back to the wiki</button>
        </div>
      ) : (
        <div className="card review-card">
          <div className="row small muted"><span className="grow">{i + 1} of {items.length}</span>
            <a href={`#/${ws}/wiki/${it.topic_id}`}>{it.topic_title}</a></div>
          <h2 className="qtext"><CitedMarkdown text={it.question} citations={[]} inline /></h2>
          {show ? (
            <>
              <div className="recall-answer"><CitedMarkdown text={it.answer} citations={[]} inline /></div>
              <div className="row rate">
                <button className="primary" disabled={busy} onClick={() => rate("got")}>Got it</button>
                <button disabled={busy} onClick={() => rate("not")}>Not yet</button>
              </div>
            </>
          ) : <button className="primary" onClick={() => setShow(true)}>Show answer</button>}
        </div>
      )}
    </div>
  );
}
