"""Encyclopedia articles: written like Wikipedia, teaching like a lesson.

The writer gets the page's type and outline, its claims by section and fact box field, and for each section that
summarises a subpage, that subpage's lead and key claims. It writes a lead, the fact box, the sections (each
"Main article: …" summary links on), inline links to other pages as [[slug]] (checked, so they always resolve), a
see-also list, and only the learning blocks its type has. Facts come only from the claims, cited [n]; an
independent check reads every sentence against them, as before.

Building the request and saving the result are separate from how the model is called, so the same article can be
written in a Claude Code session (one page) or through the Message Batches API (a rebuild).
"""

from __future__ import annotations

import re
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from intelligence.jobs.context import S, SA, enum, obj
from intelligence.services import encyclopedia as enc
from intelligence.services import lessons

_ARR = lambda item: {"type": "array", "items": item}  # noqa: E731
SUMMARY_CLAIMS = 4      # key claims of a subpage that its parent's summary section may cite
LESSON_VERSION = 2

ARTICLE_SCHEMA = obj({
    "lede": S,
    "level": enum("basics", "core", "advanced"),
    "minutes": {"type": "integer"},
    "prerequisites": SA,
    "goals": SA,
    "idea_md": S,
    "sections": _ARR(obj({"heading": S, "body_md": S})),
    "infobox": _ARR(obj({"field": S, "value_md": S})),
    "example": obj({"kind": enum("none", "worked", "case", "try", "compare"), "title": S, "intro_md": S,
                    "format": enum("code", "text"), "language": S, "content": S, "notes": SA, "try_it_md": S}),
    "misconceptions": _ARR(obj({"section": S, "belief": S, "fact_md": S, "why": S})),
    "pitfalls": _ARR(obj({"section": S, "pitfall": S, "instead_md": S})),
    "questions": _ARR(obj({"q": S, "answer": S, "claims": _ARR({"type": "integer"})})),
    "cheatsheet": _ARR(obj({"label": S, "items": SA})),
    "open_questions": SA,
    "not_yet_checked": _ARR(obj({"question": S, "field": S})),
    "disputes": SA,
    "see_also": SA,
})

BLOCK_RULES = {
    "idea": """- idea_md: "The idea in one minute": 2–3 short paragraphs giving the mental model that makes the facts make
  sense. Cite the facts.""",
    "example:worked": """- example (kind "worked"): a worked example applying the claims to one concrete, clearly hypothetical case,
  step by step. format "code" when the subject is markup, code or configuration (content is the code only), else
  "text" (Markdown). Put markers «1», «2», … where notes explain; notes[i] explains «i+1», citing claims.""",
    "example:case": """- example (kind "case"): "Case in point": one real case from the claims that shows the idea at work, told
  in a short paragraph or two with citations. format "text". notes may stay [].""",
    "example:try": """- example (kind "try"): "Try it": a hands-on exercise the reader can do (taste two wines side by side,
  observe, measure), in numbered steps, with what to notice at each step, citing the claims that explain it.
  format "text". try_it_md: what the reader should find, in one or two sentences.""",
    "example:compare": """- example (kind "compare"): "Compare": a Markdown table setting this subject beside the related pages
  listed below on the points a reader compares (format "text"; content is the table; cells cite claims of this
  page as [n] and say "—" where this page's claims don't give a value). Leave it out (kind "none") when fewer
  than two pages are comparable.""",
    "misconceptions": """- misconceptions: up to 4 things readers of this subject often believe that the claims correct. The page
  labels each part, so write no "Often thought:" or "In fact:" in front. belief: the belief, in your words; fact_md:
  what is actually so, citing the claims, adding to what its section already says rather than repeating it; why:
  one line on why the belief is easy to fall into, built only from facts on this page (no new facts about the
  world), or "" when that can't be done; section: the heading of the section it corrects. Only beliefs a reader of
  the subject might hold; never advice about checking sources. [] when there are none.""",
    "pitfalls": """- pitfalls: up to 4 things that go wrong when doing this. pitfall: the mistake; instead_md: "Do this
  instead", citing the claims; section: the heading it belongs to.""",
    "questions": """- questions: 3–6 check-yourself questions. Prefer applying the knowledge to a new case over recalling
  wording. answer: 1–3 sentences, no [n]; claims: the numbers of the claims that support it.""",
    "reference_card": """- cheatsheet: 1–4 groups for a reference card (label and short items: names, thresholds, rules). No
  citations.""",
    "open_questions": """- open_questions: up to 5 questions the field itself hasn't settled, as the claims show them (where
  sources disagree, where the evidence runs out). Not our own research gaps.""",
    "not_yet_checked": """- not_yet_checked: up to 6 things a reader would expect on this page that the claims don't give
  (e.g. "Which body certifies the estate's biodynamic farming?"). field: the fact box field it would fill, or "".
  Every fact box field without a claim belongs here.""",
}

ARTICLE_PROMPT = """You write one page of a personal encyclopedia, the way a good Wikipedia article is written, and so
that a reader comes away understanding the subject.

Page: {title}
Type: {type_name} ({type_purpose})
Place in the encyclopedia: {place}
Covers: {summary}

Two kinds of sentence, and only two:
1. Facts about the world (rules, numbers, dates, names, how things behave). Every fact comes from the claims below
   and cites them as [n] or [n][m] right after it, keeping their limitations and confidence ("in most cases",
   "medium confidence"). Where claims disagree, say so and cite both. Never cite a number not listed.
2. Explanation: why the facts fit together, what follows from them, analogies, how to apply them, and clearly
   hypothetical illustrations. No citation needed, but no new facts.
A fact the page needs but the claims don't give is not stated; it goes in not_yet_checked.
Write about the subject, never about your material: no "the claims say", "the claims do not show", "the sources
here", and no table column headed "What the claims say". A gap goes in not_yet_checked; a disagreement is stated
with both citations.

Links: you may link other pages of the encyclopedia inline as [[slug]] or [[slug|shown text]], only with slugs from
"Pages you can link". Link a page the first time its subject comes up, inside the sentence where it does; don't add
sentences pointing at other pages ("The page on oak explains this in more detail").

Return JSON:
- lede: the lead, 2–4 sentences: what the subject is and why it matters, plain language, no citations.
- level: basics, core or advanced. minutes: honest reading time for the whole page.
- prerequisites: slugs from "Pages you can link" a reader should read first, or [].
- goals: 2–4 things the reader can do afterwards, lowercase phrases starting with a verb, no citations.
- sections: the article body, one entry per section of the outline, in its order and with its exact headings:
  body_md in Markdown (no "#"/"##" headings; "###" subheadings are fine). Build from the essentials to the details;
  use a table or list where it genuinely helps. A section marked "summarises" is a short summary (one or two
  paragraphs) of that subpage, written from its lead and key claims; the page adds the "Main article" link itself.
  Leave out a section the claims give nothing for. You may add a section the claims clearly need.
- infobox: one entry per fact box field ({fields}), value_md citing the claims, or "" when no claim gives it.
{blocks}
- disputes: where the claims disagree, one short sentence per disagreement naming both sides and citing them, or [].
- see_also: slugs from "Pages you can link" a reader would want next and that the text doesn't already link, or [].
{off}
Outline:
{outline}

Claims (cite by number). Each shows the section or fact box field it was placed in:
{claims}

Pages you can link (slug: title — summary):
{links}"""

OFF = {
    "idea": 'idea_md: ""', "questions": "questions: []", "reference_card": "cheatsheet: []",
    "misconceptions": "misconceptions: []", "pitfalls": "pitfalls: []", "open_questions": "open_questions: []",
    "not_yet_checked": "not_yet_checked: []",
}


# --------------------------------------------------------------------------- the claims an article is written from

def _key_claims(conn: psycopg.Connection, page_id: Any) -> list[dict[str, Any]]:
    """A subpage's key claims: its own (fact box claims first), and when it has too few, those of the pages under
    it, nearest first. An overview such as "Wine tasting" holds no claims itself; its pages do."""
    out: list[dict[str, Any]] = []
    level = [page_id]
    for _ in range(enc.LEVELS):
        if not level or len(out) >= SUMMARY_CLAIMS:
            break
        for pid in level:
            cs = enc.page_claims(conn, pid)
            cs.sort(key=lambda c: (c["field"] is None, c["recorded_at"]))  # fact box claims are the key facts
            out += cs
        level = [r["id"] for r in conn.execute(
            """SELECT id FROM topic WHERE parent_id = ANY(%s::uuid[]) AND kind = 'topic' AND status <> 'redirect'
               ORDER BY created_at""", ([str(x) for x in level],))]
    return out


def article_claims(conn: psycopg.Connection, topic_id: Any) -> list[dict[str, Any]]:
    """The page's own claims, then the key claims of each subpage its outline summarises (tagged ``summary_of``)."""
    t = conn.execute("SELECT outline FROM topic WHERE id = %s", (topic_id,)).fetchone()
    own = enc.page_claims(conn, topic_id)
    seen = {c["claim_id"] for c in own}
    out = [dict(c) for c in own]
    for s in enc.outline_of(t or {}):
        if not s.get("page_id"):
            continue
        sub = conn.execute("SELECT id, title, status FROM topic WHERE id = %s", (s["page_id"],)).fetchone()
        if sub is None or sub["status"] == "redirect":
            continue
        n = 0
        for c in _key_claims(conn, sub["id"]):
            if n >= SUMMARY_CLAIMS:
                break
            n += 1
            if c["claim_id"] not in seen:
                seen.add(c["claim_id"])
                out.append({**c, "section": s["heading"], "field": None, "summary_of": sub["title"]})
    return out


def needs_update(conn: psycopg.Connection, topic_id: Any) -> bool:
    art = conn.execute("SELECT claim_version_ids, status FROM topic_article WHERE topic_id = %s "
                       "ORDER BY version DESC LIMIT 1", (topic_id,)).fetchone()
    current = {c["version_id"] for c in article_claims(conn, topic_id)}
    if art is None:
        return bool(current)
    return art["status"] == "stale" or set(art["claim_version_ids"]) != current


# --------------------------------------------------------------------------- the request

def linkable(conn: psycopg.Connection, t: dict[str, Any], limit: int = 40) -> list[dict[str, Any]]:
    """Pages this article may link: its parent, children, siblings, see-also pages, pages sharing its claims, and
    other pages of its subject area."""
    st = [t["status"]] if t["status"] in ("draft", "live") else ["live"]
    rows = conn.execute(
        """WITH me AS (SELECT %(id)s::uuid AS id, %(parent)s::uuid AS parent)
           SELECT DISTINCT ON (x.id) x.id, x.slug, x.title, x.summary, x.prio FROM (
             SELECT t.id, t.slug, t.title, t.summary, 0 AS prio FROM topic t, me WHERE t.id = me.parent
             UNION ALL SELECT t.id, t.slug, t.title, t.summary, 1 FROM topic t, me WHERE t.parent_id = me.id
             UNION ALL SELECT t.id, t.slug, t.title, t.summary, 2 FROM topic t, me
                       WHERE t.parent_id = me.parent AND t.id <> me.id
             UNION ALL SELECT t.id, t.slug, t.title, t.summary, 3 FROM topic_link l JOIN topic t ON t.id = l.to_id, me
                       WHERE l.from_id = me.id
             UNION ALL SELECT t.id, t.slug, t.title, t.summary, 4 FROM claim_topic a
                       JOIN claim_topic b ON b.claim_id = a.claim_id AND b.topic_id <> a.topic_id
                       JOIN topic t ON t.id = b.topic_id, me WHERE a.topic_id = me.id
             UNION ALL SELECT t.id, t.slug, t.title, t.summary, 5 FROM topic t, me
                       WHERE t.workspace_id = %(ws)s AND t.id <> me.id) x
           JOIN topic t2 ON t2.id = x.id
           WHERE t2.kind = 'topic' AND t2.type_key IS NOT NULL AND t2.status = ANY(%(st)s)
           ORDER BY x.id, x.prio""",
        {"id": t["id"], "parent": t["parent_id"], "ws": t["workspace_id"], "st": st}).fetchall()
    return sorted(rows, key=lambda r: (r["prio"], r["title"]))[:limit]


def claims_text(conn: psycopg.Connection, claims: list[dict[str, Any]]) -> str:
    evid = {r["claim_version_id"]: r["domains"] for r in conn.execute(
        """SELECT e.claim_version_id, string_agg(DISTINCT s.domain, ', ') AS domains FROM evidence_link e
           JOIN source s ON s.id = e.source_id WHERE e.claim_version_id = ANY(%s::uuid[])
           GROUP BY e.claim_version_id""", ([c["version_id"] for c in claims],))}
    lines = []
    for i, c in enumerate(claims):
        where = (f"fact box: {c['field']}" if c.get("field") else "") + \
                ("; " if c.get("field") and c.get("section") else "") + \
                (f"section: {c['section']}" if c.get("section") else "")
        if c.get("summary_of"):
            where = f"key claim of the subpage {c['summary_of']}, for the section {c['section']}"
        lines.append(f"[{i + 1}] {c['statement']}"
                     + (f" (limitations: {'; '.join(c['limitations'])})" if c.get("limitations") else "")
                     + (f" (confidence: {c['confidence']})" if c.get("confidence") else "")
                     + (f" (sources: {evid[c['version_id']]})" if evid.get(c["version_id"]) else "")
                     + (f" — {where}" if where else ""))
    return "\n".join(lines)


def build(conn: psycopg.Connection, topic_id: Any) -> dict[str, Any] | None:
    """Everything needed to write one article: the prompt, the claims, and the lookups to clean the result."""
    t = conn.execute("SELECT * FROM topic WHERE id = %s", (topic_id,)).fetchone()
    if t is None or not t["type_key"]:
        return None
    claims = article_claims(conn, topic_id)
    if not claims:
        return None
    ty = enc.get_type(conn, t["type_key"])
    blocks = [b for b in ty["blocks"] if b in enc.BLOCKS]
    subs = {str(r["id"]): r for r in conn.execute(
        """SELECT t.id, t.slug, t.title, a.lede FROM topic t LEFT JOIN LATERAL (
               SELECT lede FROM topic_article x WHERE x.topic_id = t.id ORDER BY version DESC LIMIT 1) a ON true
           WHERE t.id = ANY(%s::uuid[])""", ([s["page_id"] for s in enc.outline_of(t) if s.get("page_id")],))}
    outline_lines = []
    for s in enc.outline_of(t):
        sub = subs.get(s.get("page_id") or "")
        outline_lines.append(f"- {s['heading']}" + (
            f" — summarises [[{sub['slug']}]] {sub['title']}" + (f": {sub['lede']}" if sub["lede"] else "")
            if sub else ""))
    links = linkable(conn, t)
    example = next((b for b in blocks if b in enc.EXAMPLES), None)
    rules = [BLOCK_RULES[b] for b in blocks if b in BLOCK_RULES]
    off = [OFF[b] for b in OFF if b not in blocks]
    if not example:
        off.append('example: kind "none" with empty fields')
    prompt = ARTICLE_PROMPT.format(
        title=t["title"], type_name=ty["name"], type_purpose=ty["purpose"] or ty["name"],
        place=enc.tree_line(conn, t) or "top level", summary=t["summary"] or "(no summary)",
        fields=", ".join(ty["infobox"]) if ty["infobox"] else "none for this type: return []",
        blocks="\n".join(rules),
        off=("This page type has no " + ", ".join(o.split(":")[0] for o in off) + "; return " + "; ".join(off) + ".\n")
        if off else "",
        outline="\n".join(outline_lines) or "(no sections yet: choose them from the claims)",
        claims=claims_text(conn, claims),
        links="\n".join(f"- {r['slug']}: {r['title']}" + (f" — {r['summary']}" if r["summary"] else "")
                        for r in links) or "(none)")
    return {"topic": t, "type": ty, "blocks": blocks, "claims": claims, "prompt": prompt,
            "claims_text": claims_text(conn, claims),
            "slugs": {r["slug"]: {"id": str(r["id"]), "title": r["title"]} for r in links},
            "subs": {str(k): {"slug": v["slug"], "title": v["title"]} for k, v in subs.items()}}


# --------------------------------------------------------------------------- cleaning the result

_LINK = re.compile(r"\[\[([a-z0-9-]+)(?:\|([^\]\n]{1,80}))?\]\]")


def resolve_links(text: str, slugs: dict[str, dict[str, str]]) -> str:
    """[[slug]] and [[slug|text]] become links to known pages, written [text](wiki:<id>); unknown ones plain text."""
    def sub(m: re.Match[str]) -> str:
        page = slugs.get(m.group(1))
        shown = m.group(2) or (page["title"] if page else m.group(1).replace("-", " "))
        return f"[{shown}](wiki:{page['id']})" if page else shown
    return _LINK.sub(sub, text or "")


# The page labels a misconception's parts itself ("Often believed", "What the claims say", "Why people think so").
_LABEL = re.compile(r"^(?:often (?:thought|believed)|commonly believed|in fact|in reality|actually|why people think so)"
                    r"\s*[:,—–-]\s*", re.I)


def unlabel(text: str) -> str:
    """A misconception's part without a label of its own in front, capitalised as a sentence."""
    out = _LABEL.sub("", text, count=1)
    return out[:1].upper() + out[1:] if out != text else text


def _s(v: Any, n: int = 4000) -> str:
    return (v if isinstance(v, str) else "").strip()[:n]


def clean(raw: dict[str, Any], b: dict[str, Any]) -> tuple[str, str, dict[str, Any], list[str]]:
    """(lede, body_md, lesson, research questions) from the model's article."""
    n = len(b["claims"])
    slugs = b["slugs"]
    blocks = set(b["blocks"])
    cc = lambda x, k=20000: resolve_links(lessons.clean_citations(_s(x, k), n), slugs).strip()  # noqa: E731
    t = b["topic"]
    heads = {s["heading"].lower(): s for s in enc.outline_of(t)}
    sections, body = [], []
    written = set()
    for s in raw.get("sections") or []:
        h = " ".join(_s(s.get("heading"), 80).lstrip("#").split())
        text = cc(s.get("body_md"))
        if not h or h.lower() in written:
            continue
        sec = heads.get(h.lower())
        sub = b["subs"].get((sec or {}).get("page_id") or "")
        if not text and not sub:
            continue
        written.add(h.lower())
        h = sec["heading"] if sec else h
        main = {"id": (sec or {}).get("page_id"), "title": sub["title"]} if sub else None
        sections.append({"heading": h, "main_article": main})
        body.append(f"## {h}\n\n" + (f"Main article: [{sub['title']}](wiki:{sec['page_id']})\n\n" if sub else "") + text)
    for s in enc.outline_of(t):  # a subpage's summary section is never lost, even if the writer skipped it
        sub = b["subs"].get(s.get("page_id") or "")
        if sub and s["heading"].lower() not in written:
            sections.append({"heading": s["heading"], "main_article": {"id": s["page_id"], "title": sub["title"]}})
            body.append(f"## {s['heading']}\n\nMain article: [{sub['title']}](wiki:{s['page_id']})")
    base = lessons.clean_lesson(raw, n, {k: v["id"] for k, v in slugs.items()})
    ex = raw.get("example") or {}
    kind = ex.get("kind") if ex.get("kind") in ("worked", "case", "try", "compare") else "none"
    example = base["example"] if kind != "none" and f"example:{kind}" in blocks else None
    if example:
        example = {**example, "kind": kind, "content": resolve_links(example["content"], slugs)}
    fields = {f.lower(): f for f in b["type"]["infobox"]}
    infobox = []
    for f in raw.get("infobox") or []:
        name = fields.get(_s(f.get("field"), 60).lower())
        val = cc(f.get("value_md"), 600)
        if name and val and name not in {x["field"] for x in infobox}:
            infobox.append({"field": name, "value_md": val})
    known = {s["heading"].lower(): s["heading"] for s in sections}
    misconceptions = [{"section": known.get(_s(m.get("section"), 80).lower(), ""),
                       "belief": unlabel(_s(m.get("belief"), 300)), "fact_md": unlabel(cc(m.get("fact_md"), 1200)),
                       "why": unlabel(_s(m.get("why"), 300))}
                      for m in raw.get("misconceptions") or [] if _s(m.get("belief")) and _s(m.get("fact_md"))][:5]
    pitfalls = [{"section": known.get(_s(p.get("section"), 80).lower(), ""), "pitfall": _s(p.get("pitfall"), 300),
                 "instead_md": cc(p.get("instead_md"), 1200)}
                for p in raw.get("pitfalls") or [] if _s(p.get("pitfall")) and _s(p.get("instead_md"))][:5]
    nyc = []
    for x in raw.get("not_yet_checked") or []:
        q = _s(x.get("question"), 300)
        if q and q not in {y["question"] for y in nyc}:
            nyc.append({"question": q, "field": fields.get(_s(x.get("field"), 60).lower(), "")})
    for f in b["type"]["infobox"]:  # an empty field is something we haven't checked
        if f not in {x["field"] for x in infobox} and f not in {x["field"] for x in nyc}:
            nyc.append({"question": f"{t['title']} — {f}", "field": f})
    see_also = []
    for s in raw.get("see_also") or []:
        page = slugs.get(_s(s, 80))
        if page and page["id"] not in {x["id"] for x in see_also} and page["id"] != str(t["id"]):
            see_also.append({"id": page["id"], "title": page["title"]})
    lesson = {
        "v": LESSON_VERSION, "type": b["type"]["key"], "type_name": b["type"]["name"], "blocks": sorted(blocks),
        "level": base["level"], "minutes": base["minutes"], "prerequisites": base["prerequisites"],
        "goals": base["goals"], "idea_md": resolve_links(base["idea_md"], slugs) if "idea" in blocks else "",
        "sections": sections, "infobox": infobox, "example": example,
        "misconceptions": misconceptions if "misconceptions" in blocks else [],
        "pitfalls": pitfalls if "pitfalls" in blocks else [],
        "questions": base["questions"] if "questions" in blocks else [],
        "cheatsheet": base["cheatsheet"] if "reference_card" in blocks else [],
        "open_questions": [_s(q, 300) for q in raw.get("open_questions") or [] if _s(q)][:5]
        if "open_questions" in blocks else [],
        "not_yet_checked": nyc[:10] if "not_yet_checked" in blocks else [],
        "disputes": [resolve_links(d, slugs) for d in base["disputes"]], "see_also": see_also,
        "mistakes": [],
    }
    research = [x["question"] for x in lesson["not_yet_checked"]] + lesson["open_questions"]
    return cc(raw.get("lede"), 1200), "\n\n".join(body).strip(), lesson, research


def check_text(lede: str, body: str, lesson: dict[str, Any]) -> str:
    """The article as labelled text for the independent check."""
    out = [lessons.lesson_text(lede, body, {**lesson, "mistakes": []})]
    for f in lesson.get("infobox") or []:
        out.append(f"FACT BOX {f['field']}: {f['value_md']}")
    # One part per line and nothing around it, so a quote the checker copies is exactly the stored text.
    for m in lesson.get("misconceptions") or []:
        out += [f"MISCONCEPTION: {m['belief']}", f"WHAT THE CLAIMS SAY: {m['fact_md']}"]
        if m.get("why"):
            out.append(f"WHY PEOPLE THINK SO: {m['why']}")
    for p in lesson.get("pitfalls") or []:
        out += [f"PITFALL: {p['pitfall']}", f"INSTEAD: {p['instead_md']}"]
    return "\n".join(out)


def save(conn: psycopg.Connection, topic_id: Any, b: dict[str, Any], lede: str, body: str, lesson: dict[str, Any],
         research: list[str], job_id: Any = None) -> dict[str, Any]:
    """Store a new version of the article; see-also links and categories the writer chose are kept."""
    with conn.transaction():
        conn.execute("UPDATE topic_article SET status = 'superseded' WHERE topic_id = %s AND status <> 'superseded'",
                     (topic_id,))
        row = conn.execute(
            """INSERT INTO topic_article (topic_id, version, lede, body_md, open_questions, claim_version_ids, job_id,
                                         lesson)
               VALUES (%s, (SELECT coalesce(max(version), 0) + 1 FROM topic_article WHERE topic_id = %s),
                       %s, %s, %s, %s::uuid[], %s, %s) RETURNING id, version""",
            (topic_id, topic_id, lede, body, research[:12], [str(c["version_id"]) for c in b["claims"]], job_id,
             Jsonb(lesson))).fetchone()
        for s in lesson.get("see_also") or []:
            conn.execute("INSERT INTO topic_link (from_id, to_id) VALUES (%s,%s) ON CONFLICT DO NOTHING",
                         (topic_id, s["id"]))
        recall = lessons.sync_recall(conn, topic_id)
    return {"article_id": str(row["id"]), "version": row["version"], "recall": recall}


def pages_needing_articles(conn: psycopg.Connection, scope: str) -> list[UUID]:
    return [p["id"] for p in enc.pages(conn, scope) if needs_update(conn, p["id"])]
