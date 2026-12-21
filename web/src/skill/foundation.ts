/** A skill's instructions as steps, and which of its facts each step rests on.

The skill writer cites facts in the steps by their authors and tools ("Schurch et al. 2016", "edgeR v4"), not by id,
so the link is found again here: each fact's citations are looked for in each step's text. */
import type { Row } from "../api";

export type Step = { key: string; n: string | null; title: string; note: string | null; body: string; gist: string };

/** Split markdown on its `## ` headings. Text before the first heading is the preamble. */
export function splitSteps(md: string): { preamble: string; steps: Step[] } {
  const parts = (md ?? "").split(/^##\s+(.+)$/m);
  const preamble = parts[0].trim();
  const steps: Step[] = [];
  for (let i = 1; i < parts.length; i += 2) {
    const head = parts[i].trim(), body = (parts[i + 1] ?? "").trim();
    const m = head.match(/^step\s+(\d+[a-z]?)\s*[:.\-–]?\s*(.*)$/i);
    const title = m ? m[2] || head : head, aside = title.match(/^(.*\S)\s*\(([^()]+)\)$/);
    steps.push({ key: `${i}`, n: m ? m[1] : null, title: aside ? aside[1] : title, note: aside ? aside[2] : null, body, gist: gist(body) });
  }
  return { preamble, steps };
}

/** What a closed step says: its first line of prose, or the start of its first list, without markdown. */
function gist(body: string): string {
  const plain = (t: string) => t.replace(/\*\*|__|`/g, "").replace(/\[([^\]]+)\]\([^)]*\)/g, "$1").trim();
  const items: string[] = [];
  for (const raw of body.split("\n")) {
    const line = raw.trim();
    if (!line || line.startsWith("|") || line.startsWith("```")) { if (items.length) break; continue; }
    const li = line.match(/^(?:[-*+]|\d+[.)])\s+(.*)$/);
    if (li) { items.push(plain(li[1])); if (items.join(" · ").length > 150) break; continue; }
    if (items.length) break;
    if (line.endsWith(":")) continue;
    return plain(line);
  }
  return items.join(" · ");
}

const NOT_NAMES = new Set(["In", "The", "This", "That", "These", "Their", "For", "From", "With", "When", "Where", "Above", "Below", "Per", "On", "At", "By", "Both", "Only", "Most", "Several", "Each", "All", "Use", "See", "Fold", "Human", "Large", "Small"]);
const NOT_TERMS = new Set(["RNA", "DNA", "FDR", "DE", "DEG", "DEGs", "SDE", "QC", "PLoS", "ONE", "BMC", "RIN", "TODO", "USA", "NB", "CPM", "TPM", "FPKM", "PCR", "API", "JSON", "AND", "OR", "NOT"]);
const COMMON = new Set(["between", "because", "however", "although", "without", "through", "including", "compared", "reported", "recommended", "recommend", "described", "different", "analysis", "analyses", "methods", "results", "studies", "datasets", "samples", "sample", "performance", "performed", "showed", "suggest", "suggested", "whether", "against", "several", "authors", "original", "simulated", "simulation", "simulations", "benchmark", "benchmarks"]);
const TOOLS = /\b(apeglm|ashr|limma|voom|dearseq|winsori[sz]\w*|scotty|salmon|kallisto|sleuth|combat|sva)\b/gi;

/** The names a fact can be cited by: authors, then tools and methods. Authors count more. */
function citations(text: string): Map<string, number> {
  const keys = new Map<string, number>();
  for (const m of text.matchAll(/\b([A-Z][a-zà-öø-ÿ'’]+(?:-[A-Z][a-zà-öø-ÿ]+)?)(?=\s+(?:et al|&|and\s+[A-Z][a-z]|\(\d{4}|\d{4})|(?:,\s+[A-Z][a-zà-öø-ÿ'’]+)+,?\s+(?:&|and)\s)/g))
    if (!NOT_NAMES.has(m[1])) keys.set(m[1], 3);
  for (const m of text.matchAll(/\b(?=[A-Za-z0-9]*[A-Z])(?=[A-Za-z0-9]*[a-z0-9])[A-Za-z][A-Za-z0-9]*[A-Z0-9][A-Za-z0-9]*\b/g))
    if (!NOT_TERMS.has(m[0]) && !keys.has(m[0]) && /[a-z].*[A-Z0-9]|[A-Z].*[a-z].*[A-Z0-9]|[A-Z]{2}[a-z]/.test(m[0])) keys.set(m[0], 1);
  for (const m of text.matchAll(/\b[A-Z]{3,}\b/g)) if (!NOT_TERMS.has(m[0]) && !keys.has(m[0])) keys.set(m[0], 1);
  for (const m of text.matchAll(TOOLS)) keys.set(m[0].toLowerCase().replace(/^winsori[sz]\w*/, "winsori"), 1);
  // Long plain words are a weak hint: they place a fact that names no author the steps cite.
  for (const m of text.matchAll(/\b[a-z][a-z-]{6,}\b/g)) if (!keys.has(m[0]) && !COMMON.has(m[0])) keys.set(m[0], 0.15);
  return keys;
}

function has(text: string, key: string): boolean {
  if (/^[a-z]/.test(key)) return text.toLowerCase().includes(key);
  return new RegExp(`(^|[^A-Za-z0-9])${key.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}(?![A-Za-z0-9])`).test(text);
}

export type Foundation = {
  /** For each step key, the facts it rests on, best match first. */
  byStep: Map<string, Row[]>;
  /** Every fact in the order the steps cite them, each with the step it belongs to most. */
  order: { fact: Row; step: string | null }[];
};

/** Which facts each step rests on. A fact belongs to the steps that cite it nearly as strongly as its best one. */
export function foundation(steps: Step[], facts: Row[]): Foundation {
  const texts = steps.map((s) => `${s.title}\n${s.body}`);
  const byStep = new Map<string, Row[]>(steps.map((s) => [s.key, []]));
  const scored = facts.map((fact, i) => {
    const keys = citations(fact.latest_statement ?? fact.statement ?? "");
    // A name that every step mentions tells nothing about which step a fact belongs to.
    const score = texts.map((t) => {
      let sum = 0;
      for (const [k, w] of keys) if (has(t, k)) sum += w / texts.filter((x) => has(x, k)).length;
      return sum;
    });
    const best = Math.max(0, ...score);
    const home = best > 0 ? score.indexOf(best) : -1;
    score.forEach((v, j) => { if (best > 0 && v >= best * 0.75) byStep.get(steps[j].key)!.push(fact); });
    return { fact, i, home, step: home >= 0 ? steps[home].key : null };
  });
  scored.sort((a, b) => (a.home < 0 ? 1e6 : a.home) - (b.home < 0 ? 1e6 : b.home) || a.i - b.i);
  return { byStep, order: scored.map(({ fact, step }) => ({ fact, step })) };
}

/** "claude-opus-5-5" → "Opus 5.5". */
export function modelName(id?: string | null): string {
  const m = (id ?? "").match(/claude-([a-z]+)-(\d+)(?:-(\d+))?/);
  return m ? `${m[1][0].toUpperCase()}${m[1].slice(1)} ${m[2]}${m[3] ? `.${m[3]}` : ""}` : id ?? "";
}

/** List items of a short markdown list, for showing as chips. Null when it isn't mostly a list. */
export function chips(md: string): { items: string[]; rest: string[] } | null {
  const items: string[] = [], rest: string[] = [];
  for (const raw of (md ?? "").split("\n")) {
    const line = raw.trim(); if (!line) continue;
    const m = line.match(/^(?:[-*+]|\d+[.)])\s+(.*)$/);
    if (m) {
      const t = m[1].replace(/`/g, "");
      const bold = t.match(/^\*\*(.+?)\*\*/);
      items.push((bold ? bold[1] : t.replace(/\*\*/g, "")).replace(/[:.]\s*$/, ""));
    } else rest.push(line.replace(/\*\*/g, ""));
  }
  return items.length >= 2 && items.every((t) => t.length <= 90) ? { items, rest } : null;
}

const KIND: Record<string, string> = { boundary: "Edge case", held_out: "Held out", negative: "Should decline", representative: "Typical", regression: "Past mistake" };
export const caseKind = (k: string) => KIND[k] ?? k.replace(/_/g, " ");
/** "single_cell_out_of_scope (independent c8cdaf)" → "Single cell out of scope". */
export function caseName(n: string): string {
  const t = n.replace(/\s*\(independent [0-9a-f]+\)\s*$/i, "").replace(/_/g, " ").trim();
  return t ? t[0].toUpperCase() + t.slice(1) : n;
}
