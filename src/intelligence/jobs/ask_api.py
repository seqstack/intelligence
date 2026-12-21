"""Ask over the Claude API, in one of two modes.

Whole: every page of every subject, with its claims, and the research log go into one system prompt, laid out the
same way every time so the prompt cache serves it to the next question. Right while the encyclopedia is small.

Focused (search first): the cached system prompt holds only the map of the encyclopedia (every subject and page in
reading order, known gaps) and the research log. Hybrid search (services/search.py) picks the pages around the best
matching claims; they go in full into the question's message with other matching claims and the claims cited
earlier in the conversation. If that isn't enough, Claude can search again or open a page (Explore): three rounds
at effort low and medium, five above. Then it answers. Cost stays flat as the encyclopedia grows. The owner picks
Claude's effort level per question.

INTELLIGENCE_ASK_MODE picks the mode: auto (default) uses Whole while the encyclopedia fits in about
INTELLIGENCE_ASK_WHOLE_MAX_TOKENS (50k) tokens and Focused beyond that; whole or focused force one.

Either way one structured answer comes back:

* answer_md: facts, each sentence citing claims as [c1a2b3c4d] (refs that stay stable across questions). Code turns
  them into numbered citations and drops refs to claims Claude wasn't shown.
* view_md: Claude's own view or suggestion, kept apart from the facts and shown as such. It cites nothing.
* answerable, missing, research_prompt: what the knowledge doesn't cover, and the research that would.
* challenge: claims the owner disputes, so the UI can offer to flag them for a recheck.
* pages: pages to read more on.

Each answer records how it found its claims: in Whole mode how many of the cited claims keyword search alone would
have found; in Focused mode how many came from the first context and how many from Explore.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from intelligence.db import repo
from intelligence.runtime import anthropic_api
from intelligence.services import GateError, outline

MAX_HISTORY = 6
SHADOW_K = 40
CHARS_PER_TOKEN = 2.6
FOCUS_TOKENS = 12_000
MAX_PAGES = 10
MAX_OTHER_CLAIMS = 30
LIMIT_PREFER = 40
# Claude's effort levels: how much it thinks, and how far it may explore. Higher levels may also write longer.
EFFORTS: dict[str, dict[str, int]] = {
    "low": {"rounds": 3, "max_tokens": 8000},
    "medium": {"rounds": 3, "max_tokens": 16000},
    "high": {"rounds": 5, "max_tokens": 32000},
    "xhigh": {"rounds": 5, "max_tokens": 64000},
    "max": {"rounds": 5, "max_tokens": 64000},
}
REF_RE = re.compile(r"\[(c[0-9a-f]{8})\]")
ANY_REF_RE = re.compile(r"\s*\[(?:c[0-9a-f]{8}|o[0-9a-f]{8}|w\d{1,3})\]")


def model() -> str:
    return os.environ.get("INTELLIGENCE_ASK_MODEL", anthropic_api.DEFAULT_MODEL)


def default_effort() -> str:
    e = os.environ.get("INTELLIGENCE_ASK_EFFORT", "low").strip().lower()
    return e if e in EFFORTS else "low"


def effort_of(e: str | None) -> str:
    if not e:
        return default_effort()
    if e not in EFFORTS:
        raise GateError(f"effort must be one of {', '.join(EFFORTS)}")
    return e


def mode_setting() -> str:
    m = os.environ.get("INTELLIGENCE_ASK_MODE", "auto").strip().lower()
    return m if m in ("auto", "whole", "focused") else "auto"


def whole_max_tokens() -> int:
    return int(os.environ.get("INTELLIGENCE_ASK_WHOLE_MAX_TOKENS", "50000"))


def claim_ref(claim_id: Any) -> str:
    return "c" + str(claim_id).replace("-", "")[:8]


def page_ref(topic_id: Any) -> str:
    return "p" + str(topic_id).replace("-", "")[:8]


def note_ref(note_id: Any) -> str:
    return "o" + str(note_id).replace("-", "")[:8]


MAX_NOTES = 300
MAX_PROJECTS = 40


def owner_notes(conn: psycopg.Connection) -> tuple[str, dict[str, dict[str, Any]]]:
    """The owner's saved notes and projects as prompt text, and the notes by ref. Oldest first, so a new note only
    adds to the end of the text. "" when there are none."""
    notes = conn.execute(
        """SELECT * FROM (SELECT n.id, n.kind, n.text, n.reason, n.about, n.created_at, n.project_id,
                                 p.title AS project_title, n.workspace_id
                          FROM owner_note n LEFT JOIN project p ON p.id = n.project_id AND p.deleted_at IS NULL
                          WHERE n.faded_at IS NULL ORDER BY n.created_at DESC, n.id LIMIT %s) x
           ORDER BY created_at, id""", (MAX_NOTES,)).fetchall()
    projects = conn.execute(
        """SELECT * FROM (SELECT p.id, p.title, p.summary, p.created_at, p.parts->>'status' AS status,
                                 (SELECT coalesce(nullif(s.label, ''), (s.position + 1)::text) || '. ' || s.title FROM project_stage s
                                  WHERE s.project_id = p.id AND s.state = 'now') AS stage_now
                          FROM project p WHERE p.deleted_at IS NULL
                          ORDER BY p.updated_at DESC LIMIT %s) x ORDER BY created_at, id""", (MAX_PROJECTS,)).fetchall()
    if not notes and not projects:
        return "", {}
    out = ["<owner_notes>", "The owner's own decisions, preferences and judgements, saved from earlier conversations. "
           "They say what the owner wants or decided, not what is true about the world."]
    if projects:
        out.append("\nProjects (saved work):")
        out += [f"- {p['title']} (saved {p['created_at']:%Y-%m-%d}): {_one_line(p['summary'])[:300]}"
                + (f" Now: {_one_line(p['status'])[:200]}" if p["status"] else "")
                + (f" Current stage: {p['stage_now']}." if p["stage_now"] else "") for p in projects]
    refs: dict[str, dict[str, Any]] = {}
    if notes:
        out.append("\nNotes:")
        for n in notes:
            ref = note_ref(n["id"])
            refs[ref] = n
            out.append(f"- [{ref}] {n['kind']}" + (f" · {n['project_title']}" if n["project_title"] else "")
                       + f": {_one_line(n['text'])}" + (f" Reason: {_one_line(n['reason'])}" if n["reason"] else "")
                       + (f" (about: {', '.join(n['about'])})" if n["about"] else ""))
    out.append("</owner_notes>")
    return "\n".join(out), refs


RULES = """Rules:
- Facts come only from the claims you are shown. Cite every factual sentence with the refs of the claims that
  support it, right after the sentence, e.g. "Vin jaune ages under a veil of yeast [c1a2b3c4d]." Never add facts
  from your own knowledge, even well-known ones. Keep each claim's limitations and confidence ("in one study",
  "provisional"). Where claims disagree, say so and cite both.
- Cite each finding once. When two claims say the same thing (the same study or result, worded differently), cite
  only the one with the fuller source, e.g. the one naming the paper.
- When the question asks what is current, recent, new or emerging, notice how old the evidence is. If most of the
  claims you cite are more than five years old, say so in one sentence, naming their years.
- Pages sit in areas of the encyclopedia. If the question's terms mean different things in different areas
  (replicates in RNA-seq versus proteomics), keep them apart and say which area each part comes from.
- Findings listed in <research_log> as "not published" are not knowledge: never state them as fact or cite them.
  You may say research found them but couldn't confirm them, when the owner asks what has been researched.
- <owner_notes>, when present, hold the owner's own decisions, preferences and judgements, saved from earlier
  conversations. When the question is about what the owner decided, prefers or saved, answer from them and cite
  the note's ref, e.g. "You ruled out Vilmart [o1a2b3c4d]." A note says what the owner wants, never what is true
  about the world: don't state a note as a fact, and don't let it stand in for a claim.
- view_md is for your own judgement: suggestions, priorities, what to research next, how the pieces fit. It holds
  no facts beyond the claims and no citations. Leave it "" when the question needs no judgement.
- Fit the length to the question: a fact question gets 1–4 sentences; an overview gets a few short paragraphs or a
  list. Plain language, no headings unless the answer covers several areas.

Return:
- kind: fact (a specific fact), overview (what do we know about X), coverage (have we researched X, what is
  missing), planning (what should we research or do next), challenge (the owner disputes or corrects something),
  other.
- read_as: the question as a standalone question, resolving "it", "that" or "why?" from the conversation.
- title: a short name for the whole conversation so far, 3–7 words, naming its subject the way a person would
  file it, such as "RNA-seq analysis methods, current and emerging". Not a question, no final full stop.
- open: what the owner has asked for in this conversation that is still not answered. Start from the "Still open"
  list that follows your last answer, if there is one: drop what this answer or the knowledge now covers, keep the
  rest, and add what this question leaves unanswered. Each item has what (a short phrase) and research (one specific
  research question, ready to run, that would answer it). At most 6, most important first; [] when nothing asked
  is left unanswered.
- answerable: yes if the claims settle it, partly if they answer part, no if they don't address it. For coverage
  and planning questions, judge whether the knowledge and research log let you answer well.
- answer_md: the cited answer. If the claims don't address the question, one sentence saying so, without citations.
- view_md: your view, or "".
- missing: the specific things the knowledge doesn't cover that the question needs, each a short phrase. [] if none.
- research_prompt: one research question that would fill what is missing or that the owner asked for, specific and
  ready to run, with its scope. "" if nothing is missing and no research was asked for.
- challenge: when the owner disputes or corrects a claim, the refs of the claims concerned and one sentence on what
  the owner says. Report what the claims say; don't concede or defend beyond them. Otherwise {"claims": [],
  "summary": ""}.
- pages: up to 3 page refs (e.g. p1a2b3c4d) where the owner can read more, most relevant first.
- follow_ups: two or three short questions the owner might ask next that the knowledge can answer."""

INSTRUCTIONS = """You answer the owner's questions about their personal knowledge base, Intelligence. It holds claims
that were researched and verified against sources, organised into wiki pages by subject, plus a log of the
research done so far. Both follow below.

Page summaries and leads ("About:" and "Lead:" lines) only say what a page covers; they are not claims, so never
state anything from them as fact. "Fact box:" lines list which claims give a field's value.

""" + RULES

FOCUSED_INSTRUCTIONS = """You answer the owner's questions about their personal knowledge base, Intelligence. It holds
claims that were researched and verified against sources, organised into wiki pages by subject, plus a log of the
research done so far.

Below are <map>, every subject and page of the knowledge in reading order with its known gaps, and <research_log>.
The question's message adds <context>: the pages that best match the question, in full, and other claims that
match. The map tells you what exists; only <context> and your tools show claims.

If <context> doesn't hold what the question needs, but the map or the question suggests the knowledge might, use
the tools before answering: search_knowledge with other wordings (names, synonyms, the subject's own terms), or
read_page for a page on the map or under "Related pages not shown". When a page on the map is plainly about what
the question asks and isn't in <context>, read it rather than only naming it. Then answer from what you have.
Don't search for things the map shows aren't there: say they are missing. For coverage questions, the map and the
research log are the evidence.

Page summaries and leads (on the map, and in "About:" and "Lead:" lines) only say what a page covers. They are not
claims: never state anything from them as fact. To say it, read the page and cite its claims. A "Fact box:" line
lists which claims give a field's value (founded, location, maker…); the fact tool shows them for one field.

""" + RULES

OPEN_RULES = """Where each part of the answer comes from: the owner sees the difference, so mark it.
- A sentence that rests on a claim cites it right after the sentence, e.g. "Vin jaune ages under a veil of yeast
  [c1a2b3c4d]." Claims were researched and checked: prefer them, keep their limitations, and where what you know
  disagrees with a claim, say so and cite it.
- A sentence that rests on <web_notes> cites the source by its number, e.g. "It lists at €76 [w2]." Cite only
  sources listed there.
- A sentence that uses one of the owner's saved notes (<owner_notes>) cites it, e.g. [o1a2b3c4d].
- Everything else is your own knowledge or judgement and carries no marker. The owner knows that unmarked text is
  unchecked. Exact figures, dates and prices from memory are where you are most often wrong: give them as
  approximate, or say you aren't sure, unless a claim or a web source gives them.
- Never invent a ref. Claims in <research_log> marked "not published" are not knowledge.
- Cite each finding once: when two claims say the same thing, cite only the one with the fuller source. When the
  question asks what is current or emerging and most cited claims are more than five years old, say so.
- Build on what the owner has decided or said they prefer, in this conversation and in <owner_notes>, rather than
  arguing it again. Disagree when you have a real reason, and say why.

Write as a knowledgeable friend would in a chat: direct, opinionated where it helps, with ideas the owner may not
have thought of. Markdown is fine: short paragraphs, lists, and tables where they help compare things. Fit the
length to the question; planning a whole event can take a full answer, a quick question gets a short one.

Return:
- kind: fact, overview, coverage, planning, challenge or other.
- read_as: the question as a standalone question, resolving "it", "that" or "why?" from the conversation.
- title: a short name for the whole conversation so far, 3–7 words, naming its subject the way a person would
  file it, such as "RNA-seq analysis methods, current and emerging". Not a question, no final full stop.
- open: what the owner has asked for in this conversation that is still not answered. Start from the "Still open"
  list that follows your last answer, if there is one: drop what this answer or the knowledge now covers, keep the
  rest, and add what this question leaves unanswered. Each item has what (a short phrase) and research (one specific
  research question, ready to run, that would answer it). At most 6, most important first; [] when nothing asked
  is left unanswered.
- answerable: how far the checked claims alone settle the question: yes, partly or no.
- answer_md: the answer, with the markers above.
- view_md: "" (your view belongs in answer_md here).
- missing: facts the answer leans on that no claim gives and that would be worth checking, each a short phrase.
  [] if none.
- research_prompt: the one research question that would take this furthest, specific and ready to run, or "".
- challenge: when the owner disputes or corrects a claim, the refs of the claims concerned and one sentence on what
  the owner says. Otherwise {"claims": [], "summary": ""}.
- pages: up to 3 page refs (e.g. p1a2b3c4d) where the owner can read more, most relevant first.
- follow_ups: two or three short questions the owner might ask next."""

OPEN_INSTRUCTIONS = """You are the owner's thinking partner in Intelligence, their personal knowledge base. In this
conversation you answer the way you would in an open chat: with what you know, your opinions and recommendations,
what the owner's knowledge base and saved notes say, and what a web search found.

You are given <knowledge> (claims that were researched and verified, by subject and page, plus <research_log>),
<owner_notes> when the owner has saved any, and <web_notes> in the question's message when a search was run.
Page summaries and leads ("About:" and "Lead:" lines) only say what a page covers; they are not claims.

""" + OPEN_RULES

OPEN_FOCUSED_INSTRUCTIONS = """You are the owner's thinking partner in Intelligence, their personal knowledge base. In
this conversation you answer the way you would in an open chat: with what you know, your opinions and
recommendations, what the owner's knowledge base and saved notes say, and what a web search found.

You are given <map> (every subject and page of the knowledge, with known gaps) and <research_log>, <owner_notes>
when the owner has saved any, and in the question's message <context> (the pages and claims that best match the
question) and <web_notes> when a search was run. If the knowledge might hold more on the question, use
search_knowledge or read_page before answering. Page summaries and leads only say what a page covers; they are not
claims.

""" + OPEN_RULES

WEB_INSTRUCTIONS = """You are the first step of answering the owner's question in an open conversation. Your only job
here is to decide whether the answer needs the web and, if it does, to find what it needs. The next step writes the
answer.

Search when the question needs current or specific facts you can't be sure of from memory: prices and
availability, recent releases, producers or people you know little about, exact figures and dates, anything that
changes. Don't search for general knowledge, for opinion or for what the conversation already settled.

If no search is needed, reply with exactly: NO_SEARCH

Otherwise run a few well-aimed searches, then write short notes: one line per useful fact, in plain words, with
figures, dates and prices exactly as the pages give them, and where pages disagree. No answer and no opinions.
Don't put the owner's personal details (names, places, plans) into searches."""

# Searches per answer, by effort: a web search costs $0.01 on top of tokens.
WEB_SEARCHES = {"low": 5, "medium": 5, "high": 8, "xhigh": 8, "max": 8}
WEB_SEARCH_USD = 0.01

def short_title(raw: Any) -> str:
    """The conversation's name as the model gave it: one line, no trailing full stop or question mark, at most 80
    characters; "" when there is none worth using."""
    t = " ".join(str(raw or "").split()).strip(" .?\"'“”‘’")
    return t[:80].rstrip() if len(t) >= 3 else ""


def open_items(raw: Any) -> list[dict[str, str]]:
    """The conversation's still-open items as the model gave them: each with a phrase and a research question."""
    out: list[dict[str, str]] = []
    for x in raw or []:
        what = " ".join(str((x or {}).get("what") or "").split())[:160] if isinstance(x, dict) else ""
        if what and all(o["what"].lower() != what.lower() for o in out):
            out.append({"what": what, "research": " ".join(str(x.get("research") or "").split())[:600] or what})
    return out[:6]


SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "kind": {"type": "string", "enum": ["fact", "overview", "coverage", "planning", "challenge", "other"]},
        "read_as": {"type": "string"},
        "title": {"type": "string"},
        "answerable": {"type": "string", "enum": ["yes", "partly", "no"]},
        "answer_md": {"type": "string"},
        "view_md": {"type": "string"},
        "missing": {"type": "array", "items": {"type": "string"}},
        "research_prompt": {"type": "string"},
        "challenge": {"type": "object", "properties": {"claims": {"type": "array", "items": {"type": "string"}},
                                                       "summary": {"type": "string"}},
                      "required": ["claims", "summary"], "additionalProperties": False},
        "pages": {"type": "array", "items": {"type": "string"}},
        "follow_ups": {"type": "array", "items": {"type": "string"}},
        "open": {"type": "array", "items": {"type": "object", "properties": {"what": {"type": "string"},
                                                                         "research": {"type": "string"}},
                                            "required": ["what", "research"], "additionalProperties": False}},
    },
    "required": ["kind", "read_as", "title", "answerable", "answer_md", "view_md", "missing", "research_prompt",
                 "challenge", "pages", "follow_ups", "open"],
    "additionalProperties": False,
}

TOOLS: list[dict[str, Any]] = [
    {"name": "search_knowledge",
     "description": "Search all claims and pages of the knowledge by meaning and by words. Returns matching claims "
                    "you haven't been shown yet, each with its page, and the best matching pages. Give one to three "
                    "differently worded queries at once.",
     "input_schema": {"type": "object", "properties": {"queries": {"type": "array", "items": {"type": "string"}}},
                      "required": ["queries"], "additionalProperties": False},
     "strict": True},
    {"name": "read_page",
     "description": "Show every claim on one page of the map, by its ref (e.g. p1a2b3c4d). Claims you were already "
                    "shown are listed by ref only.",
     "input_schema": {"type": "object", "properties": {"page": {"type": "string"}},
                      "required": ["page"], "additionalProperties": False},
     "strict": True},
    {"name": "fact",
     "description": "One fact box field of a page (e.g. Founded, Location, Maker, Price) with the claims that give "
                    "its value, by the page's ref and the field's name.",
     "input_schema": {"type": "object", "properties": {"page": {"type": "string"}, "field": {"type": "string"}},
                      "required": ["page", "field"], "additionalProperties": False},
     "strict": True},
]


# --------------------------------------------------------------------------- the knowledge

CLAIMS_SQL = """SELECT DISTINCT ON (cv.claim_id) cv.claim_id, cv.id AS version_id, cv.statement, cv.limitations,
                       cv.confidence, cv.status, cv.recorded_at, c.workspace_id
                FROM claim_version cv JOIN claim c ON c.id = cv.claim_id
                ORDER BY cv.claim_id, cv.version DESC"""


WIKI_LINK_RE = re.compile(r"\[([^\]\n]+)\]\(wiki:[0-9a-f-]{36}\)")


def unlink(s: str | None) -> str:
    """Links to other wiki pages, written [text](wiki:<id>), as their text."""
    return WIKI_LINK_RE.sub(lambda m: m.group(1), s or "")


def _one_line(s: str | None) -> str:
    return " ".join((s or "").split())


class Knowledge:
    """Current claims, pages and subjects, loaded once per question, with the lookups to render and resolve refs."""

    def __init__(self, conn: psycopg.Connection) -> None:
        self.claims = {str(r["claim_id"]): r for r in conn.execute(CLAIMS_SQL)
                       if r["status"] in ("provisional", "reviewed")}
        self.flags = {str(r["claim_id"]): r["kind"] for r in conn.execute(
            "SELECT claim_id, kind FROM claim_flag WHERE status <> 'resolved'")}
        self.subjects = conn.execute("SELECT id, name, description FROM workspace ORDER BY name, id").fetchall()
        self.names = {s["id"]: s["name"] for s in self.subjects}
        # Only pages a reader sees: drafts of a rebuild and redirects are left out.
        self.topics = conn.execute("""SELECT t.id, t.workspace_id, t.slug, t.title, t.summary, t.parent_id, t.position,
                                             t.kind, t.gap_reason, t.type_key, pt.name AS type_name, a.lede
                                      FROM topic t LEFT JOIN page_type pt ON pt.key = t.type_key
                                      LEFT JOIN LATERAL (SELECT lede FROM topic_article x WHERE x.topic_id = t.id
                                                         ORDER BY version DESC LIMIT 1) a ON true
                                      WHERE t.status = 'live' ORDER BY t.created_at, t.id""").fetchall()
        self.by_id = {str(t["id"]): t for t in self.topics if t["kind"] == "topic"}
        self.placed: dict[str, list[str]] = {}
        self.where: dict[tuple[str, str], str] = {}  # (page, claim) -> "§ section" or "fact box: field"
        self.fields: dict[str, dict[str, list[str]]] = {}
        self.home: dict[str, str] = {}
        for r in conn.execute("SELECT topic_id, claim_id, section, field FROM claim_topic "
                              "ORDER BY created_at, claim_id"):
            tid, cid = str(r["topic_id"]), str(r["claim_id"])
            if tid not in self.by_id:
                continue
            self.placed.setdefault(tid, []).append(cid)
            self.home.setdefault(cid, tid)
            bits = [f"fact box: {r['field']}"] if r["field"] else []
            if r["section"]:
                bits.append(f"§ {r['section']}")
            if bits:
                self.where[(tid, cid)] = "; ".join(bits)
            if r["field"]:
                self.fields.setdefault(tid, {}).setdefault(r["field"], []).append(cid)
        self.refs = {claim_ref(cid): c for cid, c in self.claims.items()}
        self.pages = {page_ref(t["id"]): t for t in self.by_id.values()}
        self.children: dict[str, list[str]] = {}
        for s in self.subjects:
            for t in outline.in_order([t for t in self.by_id.values() if t["workspace_id"] == s["id"]]):
                if t["parent_id"] and str(t["parent_id"]) in self.by_id:
                    self.children.setdefault(str(t["parent_id"]), []).append(str(t["id"]))

    def claim_line(self, cid: str, where: bool = False, page: str | None = None) -> str:
        c = self.claims[cid]
        bits = [f"- [{claim_ref(cid)}] {_one_line(c['statement'])}"]
        if page and (page, cid) in self.where:
            bits.append(f" ({self.where[(page, cid)]})")
        if c["limitations"]:
            bits.append(f" (limits: {_one_line('; '.join(c['limitations']))})")
        meta = [x for x in (c["confidence"] and f"{c['confidence']} confidence",
                            c["status"] == "provisional" and "provisional",
                            cid in self.flags and f"owner flagged: {self.flags[cid]}") if x]
        if meta:
            bits.append(f" [{', '.join(meta)}]")
        if where:
            t = self.by_id.get(self.home.get(cid, ""))
            bits.append(f" — {self.names.get(c['workspace_id'], c['workspace_id'])}"
                        + (f", page [{page_ref(t['id'])}] {t['title']}" if t else ", not on a page yet"))
        return "".join(bits)

    def page_lines(self, t: dict[str, Any], shown: set[str], limit: int | None = None,
                   prefer: set[str] | None = None) -> list[str]:
        """A page with its claims, those not shown yet in full. Over ``limit`` characters, claims in ``prefer``
        come first and the rest are counted."""
        ref, parent = page_ref(t["id"]), self.by_id.get(str(t["parent_id"] or ""))
        lines = [f"\n## Page [{ref}] {t['title']}" + (f" ({t['type_name']})" if t.get("type_name") else "")
                 + f" — {self.names.get(t['workspace_id'], t['workspace_id'])}"
                 + (f", under {parent['title']}" if parent else "")]
        lines += self.about_lines(t)
        here = [cid for cid in self.placed.get(str(t["id"]), []) if cid in self.claims]
        new = [cid for cid in here if cid not in shown]
        also = [claim_ref(cid) for cid in here if cid in shown]
        if limit is not None:
            prefer = prefer or set()
            keep, size = set(), sum(len(x) for x in lines)
            for cid in [c for c in new if c in prefer] + [c for c in new if c not in prefer]:
                n = len(self.claim_line(cid)) + 1
                if size + n > limit and keep:
                    break
                keep.add(cid)
                size += n
            left = len(new) - len(keep)
            new = [c for c in new if c in keep]
        else:
            left = 0
        for cid in new:
            shown.add(cid)
            lines.append(self.claim_line(cid, page=str(t["id"])))
        if also:
            lines.append(f"Already shown, also on this page: {', '.join(also)}")
        if left:
            lines.append(f"({left} more claims on this page: read_page [{ref}] shows them.)")
        return lines


def _about_lines(self: Knowledge, t: dict[str, Any]) -> list[str]:
    """A page's summary and lead (they say what the page covers; they are not claims) and its fact box fields,
    each with the refs of the claims that give its value."""
    out = []
    if t.get("summary"):
        out.append(f"About: {_one_line(t['summary'])}")
    if t.get("lede"):
        out.append(f"Lead: {_one_line(unlink(t['lede']))}")
    fields = self.fields.get(str(t["id"])) or {}
    if fields:
        out.append("Fact box: " + "; ".join(f"{f}: " + ", ".join(f"[{claim_ref(c)}]" for c in cs if c in self.claims)
                                            for f, cs in fields.items()))
    return out


Knowledge.about_lines = _about_lines  # type: ignore[attr-defined]


def render_whole(k: Knowledge, conn: psycopg.Connection) -> str:
    out: list[str] = ["<knowledge>"]
    shown: set[str] = set()
    for s in k.subjects:
        ws_topics = [t for t in k.topics if t["workspace_id"] == s["id"] and t["kind"] == "topic"]
        ws_claims = [cid for cid, c in k.claims.items() if c["workspace_id"] == s["id"]]
        if not ws_topics and not ws_claims:
            continue
        out.append(f"\n# Subject: {s['name']} — {_one_line(s['description'])}")
        title_of = {t["id"]: t["title"] for t in ws_topics}
        for t in outline.in_order(ws_topics):
            up = f" (under: {title_of[t['parent_id']]})" if t["parent_id"] in title_of else ""
            out.append(f"\n## Page [{page_ref(t['id'])}] {t['title']}"
                       + (f" ({t['type_name']})" if t.get("type_name") else "") + up)
            out += k.about_lines(t)
            also = []
            for cid in k.placed.get(str(t["id"]), []):
                if cid not in k.claims:
                    continue
                if cid in shown:
                    also.append(claim_ref(cid))
                else:
                    shown.add(cid)
                    out.append(k.claim_line(cid, page=str(t["id"])))
            if also:
                out.append(f"Also on this page: {', '.join(also)}")
        rest = sorted((cid for cid in ws_claims if cid not in shown),
                      key=lambda cid: (k.claims[cid]["recorded_at"], cid))
        if rest:
            out.append(f"\n## Claims of {s['name']} not on a page yet")
            for cid in rest:
                shown.add(cid)
                out.append(k.claim_line(cid))
        out += _gap_lines(k, s)
    out.append("</knowledge>")
    out += ["", research_log(conn, k.names)]
    return "\n".join(out)


def _gap_lines(k: Knowledge, s: dict[str, Any]) -> list[str]:
    gaps = [t for t in k.topics if t["workspace_id"] == s["id"] and t["kind"] == "gap"]
    if not gaps:
        return []
    return [f"\n## Known gaps in {s['name']}"] + [f"- {g['title']}: {_one_line(g['gap_reason'])}" for g in gaps]


def render_map(k: Knowledge, conn: psycopg.Connection) -> str:
    """Every subject and page in reading order, with claim counts and known gaps; no claims. Cached per question."""
    out: list[str] = ["<map>"]
    placed = {cid for t, cids in k.placed.items() if t in k.by_id for cid in cids}
    for s in k.subjects:
        ws_topics = [t for t in k.by_id.values() if t["workspace_id"] == s["id"]]
        ws_claims = [cid for cid, c in k.claims.items() if c["workspace_id"] == s["id"]]
        if not ws_topics and not ws_claims:
            continue
        out.append(f"\n# Subject: {s['name']} — {_one_line(s['description'])}")
        for t in outline.in_order(ws_topics):
            n = sum(1 for cid in k.placed.get(str(t["id"]), []) if cid in k.claims)
            out.append(f"{'  ' * t.get('depth', 0)}- [{page_ref(t['id'])}] {t['title']}"
                       + (f" ({t['type_name']})" if t.get("type_name") else "") + f" · {n} claims"
                       + (f": {_one_line(t['summary'])[:160]}" if t["summary"] else ""))
        loose = sum(1 for cid in ws_claims if cid not in placed)
        if loose:
            out.append(f"Claims not on a page yet: {loose} (search finds them)")
        out += _gap_lines(k, s)
    out.append("</map>")
    out += ["", research_log(conn, k.names)]
    return "\n".join(out)


def snapshot(conn: psycopg.Connection) -> dict[str, Any]:
    """The whole encyclopedia and research log as prompt text, plus the lookups to resolve refs. Deterministic: the
    same knowledge gives byte-identical text, so the prompt cache holds across questions."""
    k = Knowledge(conn)
    return {"text": render_whole(k, conn), "refs": k.refs, "pages": k.pages, "claims": len(k.claims),
            "knowledge": k}


def research_log(conn: psycopg.Connection, names: dict[str, str]) -> str:
    """Each research run: when, what it asked, where it stands, and what didn't make it into the knowledge."""
    runs = conn.execute(
        """SELECT j.id, j.workspace_id, j.title, j.prompt, j.status, j.created_at, j.finished_at
           FROM research_job j WHERE j.kind = 'research' AND j.parent_job_id IS NULL
             AND j.status NOT IN ('draft', 'cancelled')
           ORDER BY j.created_at, j.id""").fetchall()
    lines = ["<research_log>"]
    for r in runs:
        counts = Counter(x["review_status"] for x in conn.execute(
            "SELECT review_status FROM finding WHERE job_id = %s", (r["id"],)))
        lines.append(f"\n- {r['created_at']:%Y-%m-%d} · {names.get(r['workspace_id'], r['workspace_id'])} · "
                     f"status {r['status']} · asked: {_one_line(r['prompt'])[:400]}")
        if counts:
            lines.append(f"  findings: {counts.get('accepted', 0)} published, {counts.get('rejected', 0)} not "
                         f"published, {counts.get('staged', 0) + counts.get('deferred', 0)} waiting")
        for f in conn.execute(
                """SELECT statement, coalesce(verification->>'verdict', review_note) AS why FROM finding
                   WHERE job_id = %s AND review_status = 'rejected' ORDER BY ordinal LIMIT 12""", (r["id"],)):
            why = _one_line((f["why"] or "").replace("not published: ", "")).split(" (")[0][:60]
            lines.append(f"  not published ({why}): {_one_line(f['statement'])[:200]}")
    lines.append("</research_log>")
    return "\n".join(lines)


# --------------------------------------------------------------------------- focused context and Explore tools

def focus(conn: psycopg.Connection, k: Knowledge, query: str, carried: list[str],
          emb: Any = None) -> tuple[str, set[str], dict[str, Any]]:
    """The question's context: claims cited earlier in the conversation, the best matching pages in full, then other
    matching claims, within FOCUS_TOKENS. Returns (text, claim ids shown, what was picked)."""
    from intelligence.services import search
    r = search.rank(conn, query, emb)
    budget = int(FOCUS_TOKENS * CHARS_PER_TOKEN)
    shown: set[str] = set()
    out: list[str] = ["<context>"]
    earlier = [cid for cid in carried if cid in k.claims]
    if earlier:
        out.append("\n## Claims cited earlier in this conversation")
        for cid in earlier:
            shown.add(cid)
            out.append(k.claim_line(cid, where=True))
    scored = {cid for cid, _ in r["claims"][:LIMIT_PREFER]}
    order = page_order(k, r["pages"])
    picked: list[str] = []
    for pid in order:
        left = budget - sum(len(x) + 1 for x in out)
        if len(picked) >= MAX_PAGES or left < budget * 0.15:
            break
        out += k.page_lines(k.by_id[pid], shown, limit=int(left * 0.8), prefer=scored)
        picked.append(pid)
    others = [cid for cid, _ in r["claims"] if cid in k.claims and cid not in shown][:MAX_OTHER_CLAIMS]
    if others:
        out.append("\n## Other claims that match")
        for cid in others:
            line = k.claim_line(cid, where=True)
            if sum(len(x) + 1 for x in out) + len(line) > budget:
                break
            shown.add(cid)
            out.append(line)
    if len(out) == 1:
        out.append("Nothing in the knowledge matches this question.")
    related = [pid for pid in order if pid not in picked]
    related += [c for p in picked for c in k.children.get(p, []) if c not in picked and c not in related]
    if related:
        out.append("\n## Related pages not shown (read_page shows them)")
        out += [f"- [{page_ref(pid)}] {k.by_id[pid]['title']}" for pid in related[:8]]
    out.append("</context>")
    return "\n".join(out), shown, {"pages": [page_ref(p) for p in picked], "lists": r["lists"]}


def page_order(k: Knowledge, ranked: list[tuple[str, float]]) -> list[str]:
    """Pages for the context, best first: the strongest matches, then the family around them (the parent page, its
    other children, the pages under them), then weaker matches. A question about Jura producers gets the producer
    pages side by side, the way an encyclopedia groups them."""
    ranked = [(pid, s) for pid, s in ranked if pid in k.by_id]
    if not ranked:
        return []
    top = ranked[0][1]
    primary = [pid for pid, s in ranked if s >= top * 0.5][:4]
    order: list[str] = []

    def add(pid: str) -> None:
        if pid not in order:
            order.append(pid)
    for pid in primary:
        add(pid)
    for pid in primary:
        up = str(k.by_id[pid]["parent_id"] or "")
        if up in k.by_id:
            add(up)
            for sib in k.children.get(up, []):
                add(sib)
        for child in k.children.get(pid, []):
            add(child)
    for pid, s in ranked:
        if s < top * 0.25:
            break
        add(pid)
    return order


def run_tool(conn: psycopg.Connection, k: Knowledge, name: str, args: dict[str, Any], shown: set[str],
             emb: Any = None) -> tuple[str, bool]:
    """One Explore tool call. Returns (text for Claude, is_error)."""
    from intelligence.services import search
    if name == "search_knowledge":
        queries = [str(q).strip() for q in args.get("queries") or [] if str(q).strip()][:3]
        if not queries:
            return "Give at least one query.", True
        out: list[str] = []
        for q in queries:
            r = search.rank(conn, q, emb)
            pages = [k.by_id[p] for p, _ in r["pages"] if p in k.by_id][:4]
            new = [cid for cid, _ in r["claims"] if cid in k.claims and cid not in shown][:12]
            out.append(f'Results for "{q}"')
            if pages:
                out.append("Pages: " + "; ".join(f"[{page_ref(t['id'])}] {t['title']}" for t in pages))
            for cid in new:
                shown.add(cid)
                out.append(k.claim_line(cid, where=True))
            if not new:
                out.append("No claims beyond those already shown.")
            out.append("")
        return "\n".join(out).strip(), False
    if name == "read_page":
        t = k.pages.get(str(args.get("page") or "").strip().strip("[]"))
        if t is None:
            return "No page with that ref. Use a ref from the map, e.g. p1a2b3c4d.", True
        return "\n".join(k.page_lines(t, shown, limit=int(FOCUS_TOKENS * CHARS_PER_TOKEN))).strip(), False
    if name == "fact":
        t = k.pages.get(str(args.get("page") or "").strip().strip("[]"))
        if t is None:
            return "No page with that ref. Use a ref from the map, e.g. p1a2b3c4d.", True
        fields = k.fields.get(str(t["id"])) or {}
        want = str(args.get("field") or "").strip().lower()
        hit = next((f for f in fields if f.lower() == want), None)
        if hit is None:
            return (f"{t['title']} has no claim for “{args.get('field')}”. Fields with claims: "
                    + (", ".join(fields) or "none") + "."), False
        lines = [f"{t['title']} — {hit}:"]
        for cid in fields[hit]:
            if cid in k.claims:
                shown.add(cid)
                lines.append(k.claim_line(cid, page=str(t["id"])))
        return "\n".join(lines), False
    return f"Unknown tool {name}.", True


# --------------------------------------------------------------------------- the call

SOURCE_MARK_RE = re.compile(r"\s*\[(?:w\d{1,3}|o\d{1,3})\]")


def _history_messages(history: list[dict[str, Any]]) -> list[dict[str, Any]]:
    msgs: list[dict[str, Any]] = []
    for h in history[-MAX_HISTORY:]:
        msgs.append({"role": "user", "content": h["question"]})
        # Web and note markers were numbered for their own answer; later answers number theirs afresh.
        text = SOURCE_MARK_RE.sub("", h.get("answer") or "") or "(no answer)"
        if h.get("view"):
            text += f"\n\nMy view: {h['view']}"
        msgs.append({"role": "assistant", "content": text})
    still = history[-1].get("open") if history else None
    if still:
        msgs[-1]["content"] += "\n\nStill open:\n" + "\n".join(f"- {o}" for o in still)
    return msgs


# --------------------------------------------------------------------------- progress, for a streamed answer

# Set while an answer is streamed to the page (POST /api/ask/stream): gets each step as it happens and the answer's
# text as Claude writes it. None otherwise, and then nothing is sent anywhere.
PROGRESS: ContextVar[Callable[[dict[str, Any]], None] | None] = ContextVar("ask_progress", default=None)
STREAMED_FIELDS = ("answer_md", "view_md")


def say(step: str) -> None:
    """Tell the page what answering is doing now, when it is watching."""
    if (emit := PROGRESS.get()) is not None:
        emit({"type": "step", "text": step})


_STRING_BODY = re.compile(r'(?:[^"\\]|\\.)*')
_CUT_ESCAPE = re.compile(r"\\u(?:[dD][89abAB][0-9a-fA-F]{2}(?:\\u?[0-9a-fA-F]{0,3})?|[0-9a-fA-F]{0,3})$")


def partial_string(text: str, field: str) -> str | None:
    """A string field's value in JSON that is still being written, as far as it has come; None before it starts.

    Stops short of an escape that isn't complete yet (or half a surrogate pair), so each value read is a prefix of
    the next one."""
    m = re.search(rf'"{field}"\s*:\s*"', text)
    if not m:
        return None
    body = _CUT_ESCAPE.sub("", _STRING_BODY.match(text, m.end()).group(0))  # type: ignore[union-attr]
    try:
        return json.loads(f'"{body}"')
    except json.JSONDecodeError:
        return None


async def _relay(stream: Any, emit: Callable[[dict[str, Any]], None], structured: bool) -> None:
    """Pass a streaming request's progress to the page: its web searches, and the answer's text as it grows. Text
    goes as {field, at, delta}: the page keeps the first ``at`` characters and adds ``delta``, so a request that
    starts the answer again (another Explore round) replaces the text instead of repeating it."""
    sent = dict.fromkeys(STREAMED_FIELDS, 0)
    async for ev in stream:
        if ev.type == "text" and structured:
            for field, n in sent.items():
                v = partial_string(ev.snapshot, field)
                if v is not None and len(v) > n:
                    emit({"type": "text", "field": field, "at": n, "delta": v[n:]})
                    sent[field] = len(v)
        elif (ev.type == "content_block_stop" and getattr(ev.content_block, "type", None) == "server_tool_use"
              and getattr(ev.content_block, "name", None) == "web_search"):
            if q := (getattr(ev.content_block, "input", None) or {}).get("query"):  # not its own filtering steps
                emit({"type": "step", "text": f"Searching the web for “{q}”"})


async def _create(**kwargs: Any) -> Any:
    """One Messages API request (tests replace this). Relays its progress when the page is watching."""
    import anthropic
    try:
        async with anthropic_api.client().beta.messages.stream(
                betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kwargs) as stream:
            if (emit := PROGRESS.get()) is not None:
                await _relay(stream, emit, "format" in (kwargs.get("output_config") or {}))
            return await stream.get_final_message()
    except anthropic.AuthenticationError as e:
        raise GateError("The Claude API refused the key. Check the key file or create a new key.") from e
    except anthropic.RateLimitError as e:
        raise GateError("The Claude API is rate limited right now; try again in a minute.") from e
    except anthropic.APIStatusError as e:
        raise GateError(f"The Claude API returned an error ({e.status_code}): {e.message}") from e
    except anthropic.APIConnectionError as e:
        raise GateError("Couldn't reach the Claude API. Check the network connection.") from e


def _output_config(effort: str) -> dict[str, Any]:
    return {"effort": effort, "format": {"type": "json_schema", "schema": SCHEMA}}


REFUSED = {"kind": "other", "answerable": "no", "answer_md": "Claude declined to answer this question.",
           "view_md": "", "missing": [], "research_prompt": "", "challenge": {"claims": [], "summary": ""},
           "pages": [], "follow_ups": []}


def _final(resp: Any, question: str) -> dict[str, Any]:
    if resp.stop_reason == "refusal":
        return {**REFUSED, "read_as": question}
    if resp.stop_reason == "max_tokens":
        raise GateError("The answer was cut off before it finished. Try a narrower question.")
    text = next((b.text for b in resp.content if b.type == "text"), "")
    try:
        return json.loads(text)
    except json.JSONDecodeError as e:
        raise GateError("The answer came back in an unreadable form; try again.") from e


class _Usage:
    def __init__(self) -> None:
        self.started = time.monotonic()
        self.tokens: Counter[str] = Counter()
        self.cost = 0.0
        self.calls = 0
        self.searches = 0
        self.model = ""

    def add(self, resp: Any) -> None:
        m = resp.model if resp.model in anthropic_api.PRICES else model()
        self.model = resp.model
        self.tokens.update(anthropic_api.usage_dict(resp.usage))
        searches = int(getattr(getattr(resp.usage, "server_tool_use", None), "web_search_requests", 0) or 0)
        self.searches += searches
        self.cost = round(self.cost + anthropic_api.cost_usd(m, resp.usage) + searches * WEB_SEARCH_USD, 6)
        self.calls += 1

    def record(self) -> dict[str, Any]:
        return {"via": "api", "model": self.model, **dict(self.tokens), "calls": self.calls,
                **({"web_searches": self.searches} if self.searches else {}),
                "ms": int((time.monotonic() - self.started) * 1000), "cost_usd": self.cost}


def _question_message(question: str, context: str = "") -> str:
    head = f"Today is {datetime.now(UTC):%Y-%m-%d}.\n\n"
    return head + (f"{context}\n\n" if context else "") + f"Question: {question}"


def _system(instructions: str, text: str, notes: str) -> list[dict[str, Any]]:
    """Instructions, then the knowledge, then the owner's notes: the notes change more often than the knowledge,
    so they come last and a new note leaves the knowledge's cache in place."""
    out = [{"type": "text", "text": instructions},
           {"type": "text", "text": text, "cache_control": {"type": "ephemeral"}}]
    if notes:
        out.append({"type": "text", "text": notes, "cache_control": {"type": "ephemeral"}})
    return out


async def call(snap_text: str, history: list[dict[str, Any]], question: str,
               effort: str = "low", *, instructions: str = INSTRUCTIONS, notes: str = "", context: str = "",
               usage: "_Usage | None" = None) -> tuple[dict[str, Any], dict[str, Any]]:
    """Whole mode: one call. Returns (structured answer, usage record). Raises GateError when it can't answer."""
    u = usage or _Usage()
    resp = await _create(
        model=model(), max_tokens=EFFORTS[effort]["max_tokens"],
        system=_system(instructions, snap_text, notes),
        messages=[*_history_messages(history), {"role": "user", "content": _question_message(question, context)}],
        output_config=_output_config(effort))
    u.add(resp)
    return _final(resp, question), u.record()


async def call_focused(map_text: str, context: str, history: list[dict[str, Any]], question: str,
                       tool: Callable[[str, dict[str, Any]], Awaitable[tuple[str, bool]]], effort: str = "low", *,
                       instructions: str = FOCUSED_INSTRUCTIONS, notes: str = "", usage: "_Usage | None" = None
                       ) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    """Focused mode: answer from the context, with Explore rounds first if Claude asks (how many depends on effort).
    Returns (structured answer, usage record, tool calls made)."""
    u = usage or _Usage()
    system = _system(instructions, map_text, notes)
    messages: list[dict[str, Any]] = [*_history_messages(history),
                                      {"role": "user", "content": [
                                          {"type": "text", "text": _question_message(question, context)}]}]
    calls: list[dict[str, Any]] = []
    rounds = EFFORTS[effort]["rounds"]
    for round_no in range(rounds + 1):
        last = round_no == rounds
        # Once Claude explores, cache up to the newest turn so each further round pays only for what it adds. The
        # first round doesn't: most questions are answered from the context alone, and a cache write costs extra.
        for msg in messages:
            if isinstance(msg["content"], list):
                for block in msg["content"]:
                    if isinstance(block, dict):
                        block.pop("cache_control", None)
        if round_no and isinstance(messages[-1]["content"], list):
            messages[-1]["content"][-1]["cache_control"] = {"type": "ephemeral"}
        resp = await _create(model=model(), max_tokens=EFFORTS[effort]["max_tokens"], system=system,
                             messages=messages, tools=TOOLS, tool_choice={"type": "none"} if last else {"type": "auto"},
                             output_config=_output_config(effort))
        u.add(resp)
        uses = [b for b in resp.content if b.type == "tool_use"]
        if resp.stop_reason != "tool_use" or not uses:
            return _final(resp, question), u.record(), calls
        messages.append({"role": "assistant", "content": resp.content})
        results = []
        for b in uses:
            text, err = await tool(b.name, dict(b.input or {}))
            calls.append({"tool": b.name, "input": dict(b.input or {}), "round": round_no + 1})
            results.append({"type": "tool_result", "tool_use_id": b.id, "content": text, "is_error": err})
        messages.append({"role": "user", "content": results})
    raise GateError("Ask kept searching without answering; try a narrower question.")


async def search_web(history: list[dict[str, Any]], question: str, effort: str, u: "_Usage"
                     ) -> tuple[str, list[dict[str, Any]]]:
    """Open mode's first step: Claude decides whether the question needs the web and searches if it does.
    Returns (<web_notes> text, the sources numbered w1, w2, … as cited there). ("", []) when it didn't search.

    A separate call because a structured answer can't carry search citations: here they come back as citations on
    the text, and become numbered sources the answer call can cite."""
    messages: list[dict[str, Any]] = [*_history_messages(history),
                                      {"role": "user", "content": _question_message(question)}]
    tools = [{"type": "web_search_20260318", "name": "web_search", "max_uses": WEB_SEARCHES[effort]}]
    content: list[Any] = []
    for _ in range(4):  # a long search can pause the turn; carry on where it stopped
        resp = await _create(model=model(), max_tokens=8000, system=WEB_INSTRUCTIONS, messages=messages, tools=tools,
                             output_config={"effort": effort})
        u.add(resp)
        content += list(resp.content)
        if resp.stop_reason != "pause_turn":
            break
        messages.append({"role": "assistant", "content": resp.content})
    sources: list[dict[str, Any]] = []
    number: dict[str, int] = {}

    def source(url: str, title: str) -> int:
        if url not in number:
            number[url] = len(sources) + 1
            sources.append({"n": number[url], "url": url, "title": _one_line(title) or url})
        return number[url]

    notes: list[str] = []
    for b in content:
        if getattr(b, "type", None) != "text":
            continue
        marks = sorted({source(c.url, getattr(c, "title", "") or "") for c in getattr(b, "citations", None) or []
                        if getattr(c, "url", None)})
        notes.append(b.text + "".join(f" [w{n}]" for n in marks))
    text = "".join(notes).strip()
    searched = any(getattr(b, "type", None) == "web_search_tool_result" for b in content)
    if not searched or text == "NO_SEARCH":
        return "", []
    if not sources:  # it searched but cited nothing: the results it saw are the sources
        for b in content:
            if getattr(b, "type", None) == "web_search_tool_result" and isinstance(b.content, list):
                for r in b.content[:8]:
                    if getattr(r, "url", None):
                        source(r.url, getattr(r, "title", "") or "")
    lines = ["<web_notes>", "What a web search found for this question. Cite a source by its number, e.g. [w1].",
             "", text or "(The search found nothing useful.)", "", "Sources:"]
    lines += [f"[w{s['n']}] {s['title']} — {s['url']}" for s in sources]
    lines.append("</web_notes>")
    return "\n".join(lines), sources


REF_TOKEN = r"(?:c[0-9a-f]{8}|o[0-9a-f]{8}|w\d{1,3})"
GROUPED_REFS_RE = re.compile(rf"\[\s*({REF_TOKEN}(?:\s*[,;]\s*{REF_TOKEN})+)\s*\]")


def split_refs(text: str) -> str:
    """"[c1, c2]" or "[c1; c2]" → "[c1] [c2]", so grouped citations resolve like single ones."""
    return GROUPED_REFS_RE.sub(lambda m: " ".join(f"[{r}]" for r in re.split(r"[\s,;]+", m.group(1)) if r), text)


def resolve(out: dict[str, Any], snap: dict[str, Any]) -> dict[str, Any]:
    """Turn refs into numbered citations and page links; drop refs to things that don't exist."""
    refs, pages = snap["refs"], snap["pages"]
    out = {**out, "answer_md": split_refs(out.get("answer_md") or ""), "view_md": split_refs(out.get("view_md") or "")}
    order: list[str] = []

    def number(m: re.Match[str]) -> str:
        ref = m.group(1)
        if ref not in refs:
            return ""
        if ref not in order:
            order.append(ref)
        return f"[{order.index(ref) + 1}]"

    answer = re.sub(r"\s*\[(c[0-9a-f]{8})\]", lambda m: (" " + number(m)) if m.group(1) in refs else "",
                    out.get("answer_md") or "")
    # Web sources keep their numbers ([w2]); notes are numbered in the order the answer uses them ([o1]).
    web = {s["n"]: s for s in snap.get("web") or []}
    notes = snap.get("notes") or {}
    used_web: list[int] = []
    used_notes: list[str] = []

    def web_mark(m: re.Match[str]) -> str:
        n = int(m.group(1))
        if n not in web:
            return ""
        if n not in used_web:
            used_web.append(n)
        return f" [w{n}]"

    def note_mark(m: re.Match[str]) -> str:
        ref = m.group(1)
        if ref not in notes:
            return ""
        if ref not in used_notes:
            used_notes.append(ref)
        return f" [o{used_notes.index(ref) + 1}]"

    answer = re.sub(r"\s*\[w(\d{1,3})\]", web_mark, answer)
    answer = re.sub(r"\s*\[(o[0-9a-f]{8})\]", note_mark, answer).strip()
    note_rows = [notes[r] for r in used_notes]
    cited = [refs[r] for r in order]
    challenged = [{"claim_id": str(refs[r]["claim_id"]), "statement": refs[r]["statement"],
                   "workspace_id": refs[r]["workspace_id"]}
                  for r in dict.fromkeys((out.get("challenge") or {}).get("claims") or []) if r in refs]
    linked = []
    for p in out.get("pages") or []:
        t = pages.get(p)
        if t and all(x["id"] != str(t["id"]) for x in linked):
            linked.append({"id": str(t["id"]), "title": t["title"], "workspace_id": t["workspace_id"]})
    return {
        "kind": out.get("kind") or "other", "answerable": out.get("answerable") or "no",
        "answer_md": answer, "view_md": ANY_REF_RE.sub("", out.get("view_md") or "").strip(),
        "missing": [str(x).strip() for x in out.get("missing") or [] if str(x).strip()][:6],
        "research_prompt": (out.get("research_prompt") or "").strip(),
        "read_as": (out.get("read_as") or "").strip(),
        "title": short_title(out.get("title")),
        "open": open_items(out.get("open")),
        "follow_ups": [str(q).strip() for q in out.get("follow_ups") or [] if str(q).strip()][:3],
        "challenge": {"claims": challenged, "summary": ((out.get("challenge") or {}).get("summary") or "").strip()}
        if challenged else None,
        "pages": linked[:3], "cited_claims": cited,
        "web_sources": [web[n] for n in sorted(used_web)],
        "notes_used": [{"n": i + 1, "id": str(r["id"]), "kind": r["kind"], "text": r["text"],
                        "project_id": str(r["project_id"]) if r.get("project_id") else None,
                        "project_title": r.get("project_title"), "workspace_id": r.get("workspace_id")}
                       for i, r in enumerate(note_rows)],
    }


def _slim(c: dict[str, Any]) -> dict[str, Any]:
    return {"claim_id": str(c["claim_id"]), "version_id": str(c["version_id"]), "statement": c["statement"],
            "limitations": c["limitations"], "confidence": c["confidence"], "status": c["status"],
            "workspace_id": c["workspace_id"]}


# --------------------------------------------------------------------------- shadow search (Whole mode)

def shadow_search(conn: psycopg.Connection, question: str, k: int = SHADOW_K) -> list[str]:
    """Claim ids the keyword search finds across all subjects: what a search-first Ask would have shown."""
    from intelligence.jobs.ask import terms
    words = terms(question)
    if not words:
        return []
    tq = " | ".join(f"{re.sub(r'[^a-z0-9]', '', w)}:*" for w in words if re.sub(r"[^a-z0-9]", "", w))
    if not tq:
        return []
    rows = conn.execute(
        """WITH cur AS (SELECT DISTINCT ON (cv.claim_id) cv.* FROM claim_version cv
                        ORDER BY cv.claim_id, cv.version DESC)
           SELECT claim_id FROM cur WHERE status IN ('provisional', 'reviewed')
             AND (tsv @@ to_tsquery('simple', %(tq)s) OR word_similarity(%(q)s, statement) > 0.35)
           ORDER BY ts_rank(tsv, to_tsquery('simple', %(tq)s)) + word_similarity(%(q)s, statement) DESC
           LIMIT %(k)s""", {"tq": tq, "q": question, "k": k}).fetchall()
    return [str(r["claim_id"]) for r in rows]


# --------------------------------------------------------------------------- answering

def pick_mode(whole_text: str) -> str:
    m = mode_setting()
    if m != "auto":
        return m
    return "whole" if len(whole_text) / CHARS_PER_TOKEN <= whole_max_tokens() else "focused"


TALKS = ("knowledge", "open")


async def answer(conn: psycopg.Connection, question: str, workspace_id: str | None = None,
                 thread_id: Any = None, effort: str | None = None, redo_of: Any = None, talk: str | None = None,
                 web: bool | None = None) -> dict[str, Any]:
    """Answer a question as a new conversation or a follow-up in ``thread_id``; record it as an 'ask' job.

    ``effort`` is Claude's effort level (EFFORTS). ``redo_of`` names an earlier answer in the thread to answer again,
    usually at a higher effort: the conversation up to that answer is the context, not the answer itself.

    ``talk`` is how a new conversation answers: "knowledge" (only from claims, the default) or "open" (Claude's own
    knowledge and judgement too, and the web when ``web``). A follow-up keeps its conversation's way."""
    from intelligence.jobs.ask import _fallback_ws, _result, thread_turns, turn_view
    question = question.strip()
    if len(question) < (1 if thread_id else 3):  # a reply in a conversation can be "6" or "yes"
        raise GateError("ask a question of at least a few words" if not thread_id else "write something first")
    effort = effort_of(effort)
    if talk is not None and talk not in TALKS:
        raise GateError("a conversation is either knowledge or open")
    anthropic_api.check_budget(conn)
    thread, history, carried = None, [], []
    if thread_id:
        thread = conn.execute("SELECT * FROM ask_thread WHERE id = %s AND deleted_at IS NULL", (thread_id,)).fetchone()
        if not thread:
            raise GateError("that conversation no longer exists")
        turns = thread_turns(conn, thread["id"])
        redone = {str((j.get("input") or {}).get("redo_of")) for j in turns}
        for j in turns:
            if redo_of and str(j["id"]) == str(redo_of):
                break
            if str(j["id"]) in redone or j["status"] != "completed":
                continue  # answered again later, or never answered: the better answer stands for it
            v = turn_view(conn, j)
            by_n = {c["n"]: claim_ref(c["claim_id"]) for c in v["citations"]}
            text = re.sub(r"\[(\d{1,3})\]", lambda m: f"[{by_n[int(m.group(1))]}]" if int(m.group(1)) in by_n else "",
                          v["answer_md"])
            # What is still open: the turn's own list, or for answers from before there was one, every gap so far.
            gaps = [o["what"] for o in v.get("open") or []] if v.get("open") is not None else list(dict.fromkeys(
                [*(history[-1].get("open") or [] if history else []), *(v.get("missing") or [])]))
            history.append({"question": j["prompt"], "answer": text, "view": v.get("view_md") or "", "open": gaps})
            carried += [str(c["claim_id"]) for c in v["citations"] if str(c["claim_id"]) not in carried]
    talk = (thread or {}).get("mode") or talk or "knowledge"
    use_web = bool((thread or {}).get("web", True) if thread else (True if web is None else web)) and talk == "open"
    k = Knowledge(conn)
    if not k.claims and talk == "knowledge":
        raise GateError("There is no knowledge to answer from yet. Start with some research, or ask in an open "
                        "conversation.")
    # A stage's lesson answers from the stage, not from the whole encyclopedia (jobs/lesson.py).
    lesson = bool((thread or {}).get("stage_id"))
    whole_text = "" if lesson else render_whole(k, conn)
    mode = "lesson" if lesson else pick_mode(whole_text)
    notes_text, note_refs = owner_notes(conn)
    ws_for_job = (thread or {}).get("workspace_id") or workspace_id or _fallback_ws(conn)
    if thread is None:
        thread = conn.execute("INSERT INTO ask_thread (workspace_id, title, mode, web) VALUES (%s, %s, %s, %s) "
                              "RETURNING *", (workspace_id, question[:160], talk, use_web if talk == "open" else True)
                              ).fetchone()
    job = conn.execute(
        """INSERT INTO research_job (workspace_id, prompt, kind, title, input, status, started_at, attempts,
                                     locked_by, thread_id, model)
           VALUES (%s,%s,'ask',%s,%s,'running',now(),1,'api',%s,%s) RETURNING *""",
        (ws_for_job, question, (f"{thread['title']}: {question}" if lesson else f"Ask: {question}")[:200],
         Jsonb({"mode": mode, "effort": effort, "talk": talk, "claims": []}), thread["id"], model())).fetchone()
    u = _Usage()
    web_text, sources = "", []
    try:
        if use_web:
            say("Deciding whether the web can help")
            web_text, sources = await search_web(history, question, effort, u)
            say(f"Took notes from {len(sources)} web {'page' if len(sources) == 1 else 'pages'}" if sources
                else "No web search needed" if not u.searches else "The web search found nothing useful")
        opened = talk == "open"
        if mode == "lesson":
            from intelligence.jobs import lesson as lessons
            raw, usage, visible, considered, trace = await lessons.answer(
                conn, k, thread, question, history, carried, effort, usage=u, notes=notes_text, web=web_text)
        elif mode == "whole":
            say(f"Reading your encyclopedia: {len(k.claims)} checked {'claim' if len(k.claims) == 1 else 'claims'}"
                if k.claims else "Your encyclopedia is empty, so this is from Claude's own knowledge")
            raw, usage = await call(whole_text, history, question, effort, usage=u, notes=notes_text, context=web_text,
                                    instructions=OPEN_INSTRUCTIONS if opened else INSTRUCTIONS)
            visible = k.refs
            considered = len(k.claims)
            trace: dict[str, Any] = {}
        else:
            raw, usage, visible, considered, trace = await _answer_focused(
                conn, k, question, history, carried, effort, usage=u, notes=notes_text, web=web_text,
                instructions=OPEN_FOCUSED_INSTRUCTIONS if opened else FOCUSED_INSTRUCTIONS)
    except Exception as e:
        reason = str(e) if isinstance(e, GateError) else f"Ask failed: {type(e).__name__}: {e}"
        conn.execute("UPDATE research_job SET status = 'failed', status_reason = %s, finished_at = now() "
                     "WHERE id = %s", (reason[:500], job["id"]))
        if isinstance(e, GateError):
            raise
        raise GateError(reason) from e
    got = resolve(raw, {"refs": visible, "pages": k.pages, "web": sources, "notes": note_refs})
    if mode == "lesson":
        got["answer_md"], got["figure_cut"] = lessons.cut_figure(got["answer_md"])
    cited = got.pop("cited_claims")
    cited_ids = {str(c["claim_id"]) for c in cited}
    if mode == "whole":
        shadow = shadow_search(conn, got["read_as"] or question)
        found = {"mode": "whole", "k": SHADOW_K, "cited": len(cited_ids), "found": len(cited_ids & set(shadow))}
    else:
        first = trace.pop("first_shown")
        found = {"mode": "focused", "cited": len(cited_ids), "found": len(cited_ids & first),
                 "from_tools": len(cited_ids - first), **trace}
    out = {**got, "cited": list(range(1, len(cited) + 1)), "shadow": found}
    # The conversation belongs to the subject most of its cited claims come from, once there is one.
    top = Counter(c["workspace_id"] for c in cited).most_common(1)
    subject = top[0][0] if top else None
    conn.execute(
        """UPDATE research_job SET status = 'completed', finished_at = now(), input = %s, output = %s, usage = %s,
                  notional_cost_usd = %s, workspace_id = coalesce(%s, workspace_id) WHERE id = %s""",
        (Jsonb({"mode": mode, "effort": effort, "talk": talk, "web": use_web, "considered": considered,
                "claims": [_slim(c) for c in cited], "searched": len(sources),
                "history": [h["question"] for h in history], "redo_of": str(redo_of) if redo_of else None}),
         Jsonb(out), Jsonb(usage), usage["cost_usd"], subject, job["id"]))
    if subject and not thread["workspace_id"]:
        conn.execute("UPDATE ask_thread SET workspace_id = %s WHERE id = %s", (subject, thread["id"]))
    # A new conversation is named by its first answer, unless it was named some other way (a lesson, a rename).
    if not history and not lesson and got.get("title") and thread["title"] == question[:160]:
        conn.execute("UPDATE ask_thread SET title = %s WHERE id = %s", (got["title"], thread["id"]))
    conn.execute("UPDATE ask_thread SET updated_at = now() WHERE id = %s", (thread["id"],))
    repo.audit(conn, "owner", "ask.answered", "research_job", job["id"], mode=mode, talk=talk,
               cost_usd=usage["cost_usd"])
    return _result(conn, thread["id"], repo.get_job(conn, job["id"]))


async def _answer_focused(conn: psycopg.Connection, k: Knowledge, question: str, history: list[dict[str, Any]],
                          carried: list[str], effort: str, *, usage: "_Usage | None" = None, notes: str = "",
                          web: str = "", instructions: str = FOCUSED_INSTRUCTIONS
                          ) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], int, dict[str, Any]]:
    from intelligence.services import search
    # A follow-up like "and for whites?" searches with the earlier question too.
    query = question if not history else f"{question} {history[-1]['question']}"

    def prepare() -> tuple[str, set[str], dict[str, Any]]:
        search.refresh(conn)
        return focus(conn, k, query, carried)

    say("Finding the parts of your encyclopedia that match")
    context, shown, picked = await asyncio.to_thread(prepare)
    first = set(shown)
    say(f"Reading {len(shown)} matching {'claim' if len(shown) == 1 else 'claims'}" if shown
        else "Nothing in your encyclopedia matches closely")

    async def tool(name: str, args: dict[str, Any]) -> tuple[str, bool]:
        label = _tool_label(k, {"tool": name, "input": args})
        say(label[:1].upper() + label[1:])
        return await asyncio.to_thread(run_tool, conn, k, name, args, shown)

    u = usage or _Usage()
    before = u.calls
    raw, record, calls = await call_focused(render_map(k, conn), context + (f"\n\n{web}" if web else ""), history,
                                            question, tool, effort, instructions=instructions, notes=notes, usage=u)
    visible = {claim_ref(cid): k.claims[cid] for cid in shown}
    trace = {"first_shown": first, "pages_shown": picked["pages"], "shown": len(shown),
             "tools": [{"tool": c["tool"], "input": c["input"], "label": _tool_label(k, c)} for c in calls],
             "rounds": record["calls"] - before - 1}
    return raw, record, visible, len(shown), trace


def _tool_label(k: Knowledge, c: dict[str, Any]) -> str:
    """What an Explore step did, in the owner's words: the searches, or the page opened."""
    if c["tool"] == "search_knowledge":
        return "searched " + ", ".join(f"“{q}”" for q in c["input"].get("queries") or [])
    t = k.pages.get(str(c["input"].get("page") or "").strip("[] "))
    if c["tool"] == "fact":
        return f"looked up {c['input'].get('field')} of “{t['title']}”" if t else "looked up a page that doesn't exist"
    return f"opened “{t['title']}”" if t else "tried to open a page that doesn't exist"
