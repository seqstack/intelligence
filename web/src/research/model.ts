// What a run looks like at one moment: pure functions over the story the API returns.
import type { Row } from "../api";
import { plain } from "../ui";

export type Agent = {
  id: string; name: string; role: string; brief: string; from: number; to: number | null; status: string;
  waits: [number, number | null][]; task_ids: string[]; findings: number;
};
export type Step = {
  seq: number; t: number; agent: string; who: string; verb: string; text: string; kind: string;
  url?: string; host?: string; key?: string; title?: string | null; finding?: string; verdict?: string; findings?: string[]; group?: Group; detail?: string | null; error?: string | null;
};
/** A note the owner sent to the run. ``t``: when it was sent. ``reply``: what the agent said it would do about it. */
export type RunNote = { id: string; text: string; t: number; read_t: number | null; with_request: boolean; status: "waiting" | "read" | "missed"; reply: string | null };
export type Group = "paper" | "official" | "web";
export type StoryData = {
  job: Row; agent: string; what: string; t0: string | null; duration: number; agents: Agent[]; steps: Step[];
  plans: { t: number; text: string }[]; notes?: RunNote[]; counts: Row; domains: Row[];
};

export const GROUPS: [Group, string][] = [
  ["paper", "Papers"], ["official", "Institutions and documentation"], ["web", "Articles and other sites"],
];
export const groupColor = (g?: string | null) => `var(--g-${g ?? "web"})`;

/** The lead is ink; helpers share out the spectrum in the order they started. */
export function agentColor(i: number, total: number): string {
  if (total < 2) return "var(--accent-text)";
  if (i <= 0) return "var(--text)";
  const helpers = total - 1;
  const k = helpers === 1 ? 1 : (i - 1) / (helpers - 1);
  return rayColor(k, helpers > 6 ? 285 : 250);
}
export const rayColor = (k: number, span = 270) => `oklch(var(--ray-l) .15 ${Math.round(40 + k * span)})`;

/** A real rainbow, red to violet: lightness, chroma and hue. Yellow is light and blue is deep, as in daylight. */
const RAINBOW = [[.63, .235, 27], [.74, .18, 57], [.86, .175, 94], [.74, .2, 145], [.74, .13, 205], [.61, .2, 258], [.54, .24, 296]];
/** The rainbow at ``k`` (0 to 1): ``line`` for light, ``text`` in the same hue but dark or light enough to read. */
export function rainbow(k: number) {
  const at = Math.max(0, Math.min(1, k)) * (RAINBOW.length - 1), i = Math.min(RAINBOW.length - 2, Math.floor(at));
  const [l, c, h] = RAINBOW[i].map((v, j) => v + (RAINBOW[i + 1][j] - v) * (at - i));
  return { line: `oklch(min(var(--ray-max), ${l.toFixed(3)}) ${c.toFixed(3)} ${h.toFixed(1)})`, text: `oklch(var(--ray-l) .15 ${h.toFixed(1)})` };
}

export type Moment = { label: string; say: string; begun: boolean; done: boolean; waiting: boolean; busy: boolean };

/** What an agent wrote, without markdown marks, task ids and bundle ids: those are for the machinery. */
/** Internal ids (bundles, job-scoped task names) taken out of an agent's text; its markdown stays. */
export const tidy = (s: string) => s
  .replace(/\s*\(bundle [0-9a-f-]{6,}\)/gi, "").replace(/ (?:under|as|to|for|in) (?:the )?(?:task(?:_id)? )?`?job-[0-9a-f]{6,}[\w-]*`?/gi, "")
  .replace(/`?job-[0-9a-f]{6,}-([a-z]+(?:-\d+)?)`?/gi, "$1");
/** The same, as plain text for one-line summaries: no bold, no heading marks. */
export const readable = (s: string) => tidy(plain(s).replace(/^#+\s*/gm, ""));
/** The first sentence that says something: not a heading, not a status line. */
export function firstSentence(s: string): string {
  const all = readable(s.replace(/^#+ .*$/gm, "")).split(/\n+|(?<=[.!?]) (?=[A-Z“"])/).map((x) => x.replace(/^[-*\s]+/, "").replace(/^note:\s*(.)/i, (_, c) => c.toUpperCase()).trim());
  return all.find((x) => x.length > 20 && !/^(status|plan)\b/i.test(x)) ?? all.find(Boolean) ?? "";
}
/** Short costs for running text. */
export const cost = (x: unknown) => (Number(x ?? 0) ? `$${Number(x).toFixed(2)}` : "");
const asked = (s: Step) => (s.detail ?? "").replace(/^Asked:\s*/, "");

/** What one agent is doing at second ``t``. */
export function momentOf(a: Agent, agents: Agent[], mine: Step[], t: number): Moment {
  const begun = t >= a.from, done = a.to !== null && t >= a.to;
  const waiting = !done && a.waits.some(([f, to]) => t >= f && (to === null || t < to));
  const base = { begun, done, waiting, busy: begun && !done && !waiting };
  if (!begun) return { ...base, label: "Not started", say: "" };
  const past = mine.filter((s) => s.t <= t);
  const last = past[past.length - 1];
  if (done) {
    const note = past.filter((s) => s.kind === "note" || (s.kind === "done" && s.text && a.id !== "main")).pop();
    const label = a.status === "stopped" ? "Stopped" : !["completed", "running"].includes(a.status) ? "Failed"
      : a.findings ? `${a.findings} ${a.findings === 1 ? "finding" : "findings"}` : "Finished";
    return { ...base, label, say: note ? firstSentence(note.text) : "" };
  }
  if (waiting) {
    const left = agents.filter((x) => x !== a && t >= x.from && (x.to === null || t < x.to)).map((x) => x.name);
    return { ...base, label: "Waiting", say: !left.length ? "Waiting for its helpers." : left.length > 3
      ? `Waiting for ${left.length} helpers to finish.` : `Waiting for ${listOf(left)}.` };
  }
  if (!last) return { ...base, label: "Starting", say: "Reading its instructions." };
  switch (last.kind) {
    case "search": return { ...base, label: "Searching", say: `Searching for ${last.text}` };
    case "read": return last.error ? { ...base, label: "Page failed", say: `${last.host || last.text} could not be opened.` }
      : { ...base, label: "Reading", say: `${last.title || last.host || last.text}. ${asked(last) ? `Looking for: ${asked(last)}` : ""}` };
    case "knowledge": return { ...base, label: "Checking", say: `${last.verb} ${last.text}`.trim() };
    case "owner": return { ...base, label: "Reading your note", say: last.text };
    case "helper": return { ...base, label: "Handing out work", say: last.text };
    case "result": return { ...base, label: "Writing up", say: "Handing over its findings." };
    case "verdict": return { ...base, label: "Giving a verdict", say: `${last.verb}: ${last.text}` };
    case "batch": return { ...base, label: "Starting", say: `Taking on ${last.text}.` };
    case "note": return { ...base, label: "Working", say: firstSentence(last.text) };
    default: return { ...base, label: "Working", say: `${last.verb} ${last.text}`.trim() };
  }
}

export function listOf(xs: string[]): string {
  return xs.length < 2 ? xs.join("") : `${xs.slice(0, -1).join(", ")} and ${xs[xs.length - 1]}`;
}

const WORDS = ["No", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten", "Eleven", "Twelve"];
export const numberWord = (n: number) => WORDS[n] ?? String(n);
export const count = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

/** The pages a run opened, in the order they were first opened. A paper's abstract, HTML and PDF are one entry. */
export type PageRow = { key: string; host: string; title: string; tail: string; url: string; group: Group; dead: boolean; t: number; ask: string };
export function pagesOf(steps: Step[]): PageRow[] {
  const by = new Map<string, PageRow>();
  for (const s of steps) {
    if (s.kind !== "read" || !s.url) continue;
    const key = s.key ?? s.url, old = by.get(key), tail = decoded(s.text.split(" › ").slice(1).join(" › "));
    if (old) { if (!s.error) old.dead = false; continue; }
    by.set(key, { key, host: key.startsWith("arxiv:") ? "arxiv.org" : s.host || s.text, title: s.title ?? "", url: s.url, group: s.group ?? "web", dead: !!s.error, t: s.t, ask: asked(s),
      tail: s.title || tail });
  }
  return [...by.values()];
}

const decoded = (s: string) => { try { return decodeURIComponent(s); } catch { return s; } };

export type Verdict = "held" | "narrower" | "out" | "open";
export function verdictOf(f: Row): Verdict {
  switch (f.verification?.verdict) {
    case "supported": return "held";
    case "partially_supported": return "narrower";
    case undefined: case null: return "open";
    default: return "out";
  }
}
export const site = (d?: string | null) => (d ?? "").replace(/^www\./, "");
export const untag = (s: string) => (s ?? "").replace(/^\[[^\]]{2,60}\]\s*/, "");
