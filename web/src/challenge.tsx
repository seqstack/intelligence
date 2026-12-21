import { useCallback, useEffect, useLayoutEffect, useRef, useState, type ReactNode, type RefObject } from "react";
import { api, type Row } from "./api";
import { go } from "./App";
import { startAsk } from "./pages/Ask";
import { toast, useAction } from "./ui";

export const FLAG_KINDS: [string, string, string][] = [
  ["wrong", "It's wrong", "wrong"],
  ["doubtful", "I doubt it", "doubtful"],
  ["outdated", "Out of date", "out of date"],
  ["research_again", "Research it again", "worth researching again"],
];
const WORD = Object.fromEntries(FLAG_KINDS.map(([k, , w]) => [k, w]));

/** A claim's open challenge, wherever the claim is shown. */
export function FlagTag({ flag }: { flag: Row }) {
  const state = flag.status === "checking" ? "re-checking" : flag.status === "result_ready" ? "re-check result waiting" : "marked";
  return <span className="flag-tag" title="You challenged this claim. It stays marked until you decide.">
    <span aria-hidden="true">⚑</span> {flag.status === "open" ? `Marked ${WORD[flag.kind] ?? flag.kind}` : `${cap(WORD[flag.kind] ?? flag.kind)} · ${state}`}</span>;
}
const cap = (s: string) => s.charAt(0).toUpperCase() + s.slice(1);

/** Pick a reason, add a note, mark the claim (and start a re-check unless told not to). */
export function FlagForm({ claimId, quote, topicId, onDone, compact }:
  { claimId: string; quote?: string; topicId?: string; onDone: (flag: Row) => void; compact?: boolean }) {
  const [kind, setKind] = useState<string | null>(null);
  const [note, setNote] = useState("");
  const { run, busy } = useAction();
  const send = (recheck: boolean) => run(() => api.post(`/claims/${claimId}/flags`,
    { kind, note, quote: quote ?? "", topic_id: topicId ?? null, recheck })).then((f) => f && onDone(f));
  if (!kind) {
    return (
      <div className={`flag-kinds${compact ? " compact" : ""}`} role="group" aria-label="What is wrong with it?">
        {FLAG_KINDS.map(([k, label]) => <button key={k} className="flag-kind" onClick={() => setKind(k)}>{label}</button>)}
      </div>
    );
  }
  return (
    <div className="flag-form">
      <div className="row"><b className="grow">{kind === "research_again" ? "Research this claim again" : `Mark it as ${WORD[kind]}`}</b>
        <button className="ghost small" onClick={() => setKind(null)}>Back</button></div>
      <label className="small muted" htmlFor={`flag-note-${claimId}`}>What makes you think so? Optional, but it helps the re-check.</label>
      <textarea id={`flag-note-${claimId}`} rows={3} value={note} onChange={(e) => setNote(e.target.value)}
        placeholder="For example: the docs changed this in 2025" />
      <p className="small muted">Until you settle it, the claim is marked in pages, answers and skills that use it. A re-check
        reads its sources again and looks for newer ones; you decide on the result.</p>
      <div className="row">
        <button className="primary" disabled={busy} onClick={() => send(true)}>Mark and re-check</button>
        <button disabled={busy} onClick={() => send(false)}>Only mark it</button>
      </div>
    </div>
  );
}

// --------------------------------------------------------------------------- selection popover

type Pick = { quote: string; x: number; top: number; bottom: number; claims: Row[] };

/** Select any text in ``root`` to ask about it, dig deeper, copy it with its citation, or say it's wrong. */
export function SelectionPopover({ root, citations, ws, topicId, onFlagged }:
  { root: RefObject<HTMLElement | null>; citations: Row[]; ws: string; topicId?: string; onFlagged: () => void }) {
  const [pick, setPick] = useState<Pick | null>(null);
  const [step, setStep] = useState<"menu" | "flag" | "sent">("menu");
  const [claim, setClaim] = useState<Row | null>(null);
  const [sent, setSent] = useState<Row | null>(null);
  const pop = useRef<HTMLDivElement>(null);
  const { run, busy } = useAction();

  const read = useCallback(() => {
    const sel = window.getSelection();
    const el = root.current;
    if (!sel || sel.isCollapsed || !el || sel.rangeCount === 0) return;
    const range = sel.getRangeAt(0);
    if (!el.contains(range.commonAncestorContainer)) return;
    const quote = sel.toString().replace(/\s+/g, " ").trim();
    if (quote.length < 8) return;
    const block = (range.startContainer.nodeType === 1 ? range.startContainer as Element : range.startContainer.parentElement)
      ?.closest("p, li, td, blockquote, .recall-answer, .why, .fix, h2, h3") ?? range.commonAncestorContainer.parentElement;
    const inRange = [...el.querySelectorAll("[data-cite]")].filter((s) => range.intersectsNode(s));
    const inBlock = block ? [...block.querySelectorAll("[data-cite]")] : [];
    // Also the citation right after the selection, in the same sentence.
    const ns = [...new Set([...inRange, ...inBlock].map((s) => Number(s.getAttribute("data-cite"))))];
    const claims = ns.map((n) => citations.find((c) => c.n === n)).filter(Boolean) as Row[];
    const r = range.getBoundingClientRect();
    setPick({ quote, claims, x: Math.min(Math.max(r.left + r.width / 2, 210), window.innerWidth - 210), top: r.top, bottom: r.bottom });
    setClaim(claims[0] ?? null);
    setStep("menu");
    setSent(null);
  }, [root, citations]);

  useEffect(() => {
    const up = (e: Event) => {
      if (pop.current?.contains(e.target as Node)) return;
      setTimeout(read, 0);
    };
    const down = (e: Event) => { if (!pop.current?.contains(e.target as Node)) setPick(null); };
    const esc = (e: KeyboardEvent) => { if (e.key === "Escape") setPick(null); };
    const el = root.current;
    el?.addEventListener("mouseup", up);
    el?.addEventListener("keyup", up);
    el?.addEventListener("touchend", up);
    el?.addEventListener("copy", up);
    document.addEventListener("mousedown", down);
    document.addEventListener("keydown", esc);
    const scroll = () => setPick((p) => (p && step === "menu" ? null : p));
    window.addEventListener("scroll", scroll, { passive: true });
    return () => {
      el?.removeEventListener("mouseup", up);
      el?.removeEventListener("keyup", up);
      el?.removeEventListener("touchend", up);
      el?.removeEventListener("copy", up);
      document.removeEventListener("mousedown", down);
      document.removeEventListener("keydown", esc);
      window.removeEventListener("scroll", scroll);
    };
  }, [root, read, step]);

  // Above the selection when it fits, else below it; never outside the window.
  const [y, setY] = useState<number | null>(null);
  useLayoutEffect(() => {
    if (!pick || !pop.current) { setY(null); return; }
    const h = pop.current.offsetHeight, min = 68, max = window.innerHeight - h - 8;
    const above = pick.top - h - 10;
    setY(Math.max(min, Math.min(max, above >= min ? above : pick.bottom + 10)));
  }, [pick, step, claim]);

  if (!pick) return null;
  const close = () => { setPick(null); window.getSelection()?.removeAllRanges(); };
  const ask = () => { close(); startAsk(ws, `Tell me more about this: “${pick.quote.slice(0, 300)}”`); };
  const dig = async () => {
    const r = await run(() => api.post(`/workspaces/${ws}/jobs`, { prompt: `Dig deeper into this statement and what it depends on: "${pick.quote.slice(0, 500)}"`, mode: "auto" }),
      "Research started");
    if (r) { close(); go({ ws, section: "studio", id: r.id }); }
  };
  const copy = async () => {
    const cite = pick.claims.length ? `\n\nSource claims:\n${pick.claims.map((c) => `[${c.n}] ${c.statement}`).join("\n")}` : "";
    await navigator.clipboard.writeText(`“${pick.quote}”${cite}`);
    toast("Copied with citation");
    close();
  };
  const style = { left: pick.x, top: y ?? pick.top, visibility: y === null ? "hidden" as const : undefined };
  return (
    <div ref={pop} className="sel-pop" style={style} role="dialog" aria-label="About the selected text">
      {step === "menu" && <>
        <div className="sel-head">
          {claim ? <>
            <b className="note-n">{claim.n}</b>
            <span className="grow">Backed by claim {claim.n}{claim.confidence && ` · ${claim.confidence} confidence`}
              {claim.flag && <> · <FlagTag flag={claim.flag} /></>}</span>
            <a href={`#/${ws}/knowledge/${claim.claim_id}`} onClick={close}>How we know</a>
          </> : <span className="grow muted">Claude's explanation, not a verified claim. Dig deeper to check it.</span>}
        </div>
        {pick.claims.length > 1 && (
          <div className="sel-claims" role="group" aria-label="Which claim">
            {pick.claims.map((c) => <button key={c.n} className={`chip-btn small${c.n === claim?.n ? " on" : ""}`}
              aria-pressed={c.n === claim?.n} title={c.statement} onClick={() => setClaim(c)}>Claim {c.n}</button>)}
          </div>
        )}
        <div className="sel-actions">
          <button onClick={ask}>Ask about this</button>
          <button disabled={busy} onClick={dig}>Dig deeper</button>
          <button onClick={copy}>Copy with citation</button>
        </div>
        {claim && <button className="sel-wrong" onClick={() => setStep("flag")}>Something wrong with it?</button>}
      </>}
      {step === "flag" && claim && (
        <div className="sel-flag">
          <p className="small sel-quote">Claim {claim.n}: {claim.statement}</p>
          <FlagForm claimId={claim.claim_id} quote={pick.quote} topicId={topicId} compact
            onDone={(f) => { setSent(f); setStep("sent"); onFlagged(); }} />
        </div>
      )}
      {step === "sent" && sent && (
        <div className="sel-sent">
          <p><b>Marked as {WORD[sent.kind]}.</b> {sent.recheck
            ? "A re-check is reading the claim's sources again and searching for newer ones. You decide on the result."
            : "It stays marked until you settle it."}</p>
          <div className="row">
            {sent.recheck && <a className="button small primary" href={`#/${ws}/studio/${sent.recheck.id}`} onClick={close}>Watch it work</a>}
            <button className="small" onClick={close}>Done</button>
          </div>
        </div>
      )}
    </div>
  );
}

export function Hint({ children }: { children: ReactNode }) {
  return <p className="sel-hint small muted">{children}</p>;
}
