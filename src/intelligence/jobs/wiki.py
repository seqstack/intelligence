"""Wiki jobs: organise claims into topics, write cited articles, draw banners.

* wiki_organize proposes topics, claim assignments and gaps. Owner-edited topics
  keep their title and summary; owner assignments and owner removals are respected.
  Claims not yet on a page are marked NEW and go into existing topics where they fit,
  so pages are rewritten rather than new ones split off. It queues articles for
  topics whose claims changed.
* topic_article writes a lesson from the topic's current claims: facts only from the
  claims, cited [n]; a teaching layer (mental model, worked example, mistakes,
  check-yourself questions, reference card) explains them. Facts the lesson needs but
  lacks become open questions. When the topic has no banner it queues one.
* topic_banner picks a style (random, avoiding the topic's recent styles). For SVG
  styles Claude draws the SVG and it is sanitised; for painterly styles Claude writes
  a prompt, the local image model paints it and the result is re-encoded. The banner
  becomes current unless the owner locked it.
"""

from __future__ import annotations

import random
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import anyio
import psycopg
from psycopg.types.json import Jsonb

from intelligence.jobs.context import Interrupted, JobContext, S, SA, enum, obj, structured_profile
from intelligence.services import banner_styles, banners, image_render, lessons, outline
from intelligence.services import wiki as wiki_svc
from intelligence.services.banners import SvgRejected

# --------------------------------------------------------------------------- organize

ORGANIZE_SCHEMA = obj({
    "topics": {"type": "array", "items": obj({"slug": S, "title": S, "summary": S, "parent_slug": S,
                                              "claims": SA})},
    "gaps": {"type": "array", "items": obj({"title": S, "reason": S, "parent_slug": S})},
})

ORGANIZE_PROMPT = """You organise a personal knowledge base into wiki topics a person would want to browse.

Workspace: {ws_name} — {ws_desc}

Below are the current claims (reviewed knowledge), each with a ref like c12, and the existing topics.
Return the full set of topics after your changes:
- Reuse an existing topic's slug when it covers the same subject (keeps its page, banner and history).
  Topics marked OWNER keep their title and summary whatever you return; you may still add claims to them.
- Topics are subjects a reader would look up, named plainly (2–5 words), not sentences. {sizing}
- Grow the wiki by adding to the pages it has. Claims marked NEW are not on any page yet: put each one in the
  existing topic (or two) whose subject it belongs to, even if that page grows; the page is then rewritten with
  it. Create a topic only for a subject no existing topic covers, and only for at least 2 claims unless it is
  clearly distinct. Split a topic only when it holds more than about 20 claims that fall into clearly separate
  subjects, and keep its slug for the larger part.
- Each claim belongs to 1 or 2 topics.
- Arrange the topics like a book, with parent_slug. Topics at the top ("") are the chapters: aim for {chapters}.
  A chapter's own page introduces it. Its other topics sit under it, and a topic that is a detail of one of
  those (a case, a company, a method, a dispute) sits under that one. Three levels at most. Leave a topic
  alone at the top only if it fits in no chapter. Keep the present arrangement where it still works.
- Return the topics in reading order: the chapter a newcomer should start with first, then each next one, with
  a chapter's topics right after it.
- summary: one sentence saying what the topic covers.
- gaps: up to 5 subjects the workspace clearly needs but the claims do not cover yet, each with a short reason.
  Do not list a gap that an existing claim already answers. Statements under "Found but not confirmed" are
  research leads the verifier could not confirm: they are not knowledge, but a subject several of them point
  to is a good gap. parent_slug: the chapter a gap belongs to, or "".
- Do not assign claims listed under "Owner removed".

Existing topics:
{topics}

Owner removed (claim ref -> topic slug):
{removed}

Found but not confirmed (not knowledge; hints for gaps only):
{unconfirmed}

Claims:
{claims}"""


def unconfirmed_findings(conn: Any, ws: str, limit: int = 20) -> list[dict[str, Any]]:
    """Recent findings the verifier kept out of the knowledge base, newest first."""
    return conn.execute(
        """SELECT f.statement, coalesce(replace(f.verification->>'verdict', '_', ' '), 'not confirmed') AS reason
           FROM finding f JOIN research_job j ON j.id = f.job_id
           WHERE f.workspace_id = %s AND f.review_status = 'rejected' AND f.review_note LIKE 'not published:%%'
           ORDER BY j.created_at DESC, f.ordinal LIMIT %s""", (ws, limit)).fetchall()


def _ref_map(claims: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {f"c{i + 1}": c for i, c in enumerate(claims)}


def rebuild_running(conn: Any) -> bool:
    return bool(conn.execute("SELECT 1 FROM research_job WHERE kind = 'wiki_rebuild' "
                             "AND status IN ('queued','running','paused') LIMIT 1").fetchone())


def encyclopedia_live(conn: Any) -> bool:
    return bool(conn.execute("SELECT 1 FROM topic WHERE type_key IS NOT NULL AND status = 'live' LIMIT 1").fetchone())


async def wiki_organize(ctx: JobContext) -> tuple[str, str | None]:
    """Organise new claims. Once the encyclopedia is live, the organiser seeds, places and shapes across all
    subjects; before that, the subject's wiki is organised the old way. While a rebuild runs, it waits."""
    from datetime import UTC, datetime, timedelta
    conn = ctx.conn
    if rebuild_running(conn):
        raise Interrupted("paused", "waiting for the encyclopedia rebuild to finish",
                          datetime.now(UTC) + timedelta(minutes=30))
    if encyclopedia_live(conn):
        from intelligence.jobs import organiser
        from intelligence.services import articles
        result = await organiser.organise(ctx, "live")
        queued = 0
        for pid in articles.pages_needing_articles(conn, "live"):
            wiki_svc.enqueue_article(conn, conn.execute("SELECT workspace_id FROM topic WHERE id = %s",
                                                        (pid,)).fetchone()["workspace_id"], pid,
                                     actor="system", parent=ctx.id)
            queued += 1
        ctx.update(output={**result, "articles_queued": queued})
        return "completed", None
    return await legacy_organize(ctx)


async def legacy_organize(ctx: JobContext) -> tuple[str, str | None]:
    conn, ws = ctx.conn, ctx.ws
    claims = wiki_svc.current_claims(conn, ws)
    if not claims:
        ctx.update(output={"topics": 0, "reason": "no claims yet"})
        return "completed", "no claims to organise yet"
    refs = _ref_map(claims)
    by_claim = {str(c["claim_id"]): r for r, c in refs.items()}
    topics = outline.in_order(conn.execute("SELECT * FROM topic WHERE workspace_id = %s AND kind = 'topic'",
                                           (ws,)).fetchall())
    slug_of = {t["id"]: t["slug"] for t in topics}
    assigned: dict[Any, list[str]] = {}
    for a in conn.execute("""SELECT ct.claim_id, ct.topic_id, ct.assigned_by FROM claim_topic ct
                             JOIN topic t ON t.id = ct.topic_id WHERE t.workspace_id = %s""", (ws,)):
        r = by_claim.get(str(a["claim_id"]))
        if r:
            assigned.setdefault(a["topic_id"], []).append(r + ("*" if a["assigned_by"] == "owner" else ""))
    exclusions = set((ctx.workspace.get("config") or {}).get("wiki_exclusions") or [])
    removed = []
    for ex in exclusions:
        cid, _, tid = ex.partition(":")
        if cid in by_claim and any(str(t["id"]) == tid for t in topics):
            removed.append(f"{by_claim[cid]} -> {next(t['slug'] for t in topics if str(t['id']) == tid)}")
    n = len(claims)
    placed = {r.rstrip("*") for rs in assigned.values() for r in rs}
    sizing = ("Every topic should hold at least 2 claims unless it is clearly distinct." if topics else
              f"Aim for about {f'{max(2, n // 6)}–{max(3, n // 3)}' if n > 6 else '1–3'} topics for {n} claims; "
              "every topic should hold at least 2 claims unless it is clearly distinct.")
    prompt = ORGANIZE_PROMPT.format(
        ws_name=ctx.workspace["name"], ws_desc=ctx.workspace["description"], sizing=sizing,
        chapters=f"{max(2, n // 30)}–{max(4, n // 15)}" if n > 20 else "1–3",
        topics="\n".join(f"- {t['slug']}{' (OWNER)' if t['edited_by_owner'] else ''}: {t['title']} — {t['summary']}"
                         f" [parent: {slug_of.get(t['parent_id'], '')}] claims: {', '.join(assigned.get(t['id'], []))}"
                         for t in topics) or "(none yet)",
        removed="\n".join(removed) or "(none)",
        unconfirmed="\n".join(f"- {u['statement'][:200]} ({u['reason']})" for u in unconfirmed_findings(conn, ws))
        or "(none)",
        claims="\n".join(f"- {r}{'' if r in placed or not topics else ' (NEW)'}: {c['statement'][:300]}"
                         for r, c in refs.items()))
    o = await ctx.session(prompt, structured_profile("wiki_organize", ORGANIZE_SCHEMA, max_turns=3, budget=1.0))
    ctx.ensure(o)
    plan = o.result.structured_output or {}
    result = apply_organization(ctx, plan, refs, topics, exclusions)
    ctx.update(output=result)
    return "completed", None


def apply_organization(ctx: JobContext, plan: dict[str, Any], refs: dict[str, dict[str, Any]],
                       topics: list[dict[str, Any]], exclusions: set[str]) -> dict[str, Any]:
    """Apply an organize plan. Pure DB work, separate from the session for testing."""
    conn, ws = ctx.conn, ctx.ws
    by_slug = {t["slug"]: t for t in topics}
    seen: dict[str, Any] = {}

    def planned(ref: str | None) -> Any:
        hit = seen.get(ref or "") or (seen.get(wiki_svc.slugify(ref)) if ref else None)
        return hit[0] if hit else None
    created = 0
    with conn.transaction():
        for p in plan.get("topics") or []:
            title = (p.get("title") or "").strip()
            if not title:
                continue
            slug = p.get("slug") if p.get("slug") in by_slug else wiki_svc.slugify(p.get("slug") or title)
            if slug in seen:
                continue
            t = by_slug.get(slug)
            if t is None:
                tid = conn.execute(
                    """INSERT INTO topic (workspace_id, slug, title, summary) VALUES (%s,%s,%s,%s)
                       ON CONFLICT (workspace_id, slug) WHERE type_key IS NULL DO UPDATE SET kind = 'topic' RETURNING id""",
                    (ws, slug, title[:120], (p.get("summary") or "")[:400])).fetchone()["id"]
                created += 1
            else:
                tid = t["id"]
                if not t["edited_by_owner"]:
                    conn.execute("UPDATE topic SET title = %s, summary = %s, updated_at = now() WHERE id = %s",
                                 (title[:120], (p.get("summary") or "")[:400], tid))
            seen[slug] = (tid, p)
        # Agent assignments are rebuilt; owner assignments stay.
        conn.execute("""DELETE FROM claim_topic ct USING topic t WHERE t.id = ct.topic_id AND t.workspace_id = %s
                        AND ct.assigned_by = 'agent'""", (ws,))
        assignments = 0
        for slug, (tid, p) in seen.items():
            for r in p.get("claims") or []:
                c = refs.get(r.strip().rstrip("*"))
                if c is None or f"{c['claim_id']}:{tid}" in exclusions:
                    continue
                assignments += conn.execute(
                    "INSERT INTO claim_topic (claim_id, topic_id, assigned_by) VALUES (%s,%s,'agent') "
                    "ON CONFLICT DO NOTHING", (c["claim_id"], tid)).rowcount
        for i, (slug, (tid, p)) in enumerate(seen.items()):
            parent = planned(p.get("parent_slug"))
            t = by_slug.get(slug)
            conn.execute("UPDATE topic SET position = %s WHERE id = %s", (i, tid))
            if t is None or not t["edited_by_owner"]:
                conn.execute("UPDATE topic SET parent_id = %s WHERE id = %s",
                             (parent if parent != tid else None, tid))
        # Agent topics the plan dropped and that hold nothing the owner chose disappear.
        removed = conn.execute(
            """DELETE FROM topic t WHERE t.workspace_id = %s AND t.kind = 'topic' AND NOT t.edited_by_owner
               AND NOT t.banner_locked AND NOT (t.id = ANY(%s::uuid[]))
               AND NOT EXISTS (SELECT 1 FROM claim_topic ct WHERE ct.topic_id = t.id)""",
            (ws, [str(v[0]) for v in seen.values()])).rowcount
        conn.execute("DELETE FROM topic WHERE workspace_id = %s AND kind = 'gap' AND NOT edited_by_owner", (ws,))
        gaps = 0
        for g in (plan.get("gaps") or [])[:5]:
            if not (g.get("title") or "").strip():
                continue
            gaps += conn.execute(
                """INSERT INTO topic (workspace_id, slug, title, summary, kind, gap_reason, parent_id)
                   VALUES (%s,%s,%s,'', 'gap', %s, %s) ON CONFLICT (workspace_id, slug) WHERE type_key IS NULL DO NOTHING""",
                (ws, "gap-" + wiki_svc.slugify(g["title"]), g["title"][:120], (g.get("reason") or "")[:400],
                 planned(g.get("parent_slug")))).rowcount
        outline.tidy(conn, ws)
    articles = banners_q = 0
    for tid, _ in seen.values():
        if wiki_svc.article_needs_update(conn, tid):
            wiki_svc.enqueue_article(conn, ws, tid, actor="system", parent=ctx.id)
            articles += 1
        elif outline.gets_banner(conn, tid) and conn.execute(
                "SELECT banner_id IS NULL AND NOT banner_locked AS b FROM topic WHERE id = %s", (tid,)).fetchone()["b"]:
            wiki_svc.enqueue_banner(conn, ws, tid, actor="system", parent=ctx.id)
            banners_q += 1
    return {"topics": len(seen), "created": created, "removed": removed, "assignments": assignments,
            "gaps": gaps, "articles_queued": articles, "banners_queued": banners_q}


# --------------------------------------------------------------------------- article

_ARR = lambda item: {"type": "array", "items": item}  # noqa: E731

ARTICLE_SCHEMA = obj({
    "lede": S,
    "level": enum("basics", "core", "advanced"),
    "minutes": {"type": "integer"},
    "prerequisites": SA,
    "goals": SA,
    "idea_md": S,
    "body_md": S,
    "example": obj({"title": S, "intro_md": S, "format": enum("code", "text"), "language": S, "content": S,
                    "notes": SA, "try_it_md": S}),
    "mistakes": _ARR(obj({"title": S, "why_md": S, "fix": S})),
    "questions": _ARR(obj({"q": S, "answer": S, "claims": _ARR({"type": "integer"})})),
    "cheatsheet": _ARR(obj({"label": S, "items": SA})),
    "open_questions": SA,
    "disputes": SA,
})

ARTICLE_PROMPT = """You turn reviewed claims into a lesson: one page of a personal wiki. The reader should come
away understanding the topic and able to apply it, not just knowing the facts.

Workspace: {ws_name} — {ws_desc}
Topic: {title}
Covers: {summary}
{related}
Claims (cite by number):
{claims}

A lesson has two kinds of sentence, and only two:
1. Facts about the world: rules, requirements, numbers, dates, how products, systems or people behave. Every
   fact must come from the claims above and cite them as [n] or [n][m] right after the statement. Carry their
   limitations and confidence honestly ("in most cases", "medium confidence"). Never cite a number not listed.
   Where claims disagree, say so and cite both.
2. Teaching: why the facts fit together, what follows from them logically, analogies, how to apply them, and
   illustrations with clearly hypothetical cases (example.com, "a shop selling kettles"). These need no citation,
   but must not slip in new facts.
If the lesson needs a fact the claims don't give, do not state it: put it in open_questions instead.

Return JSON:
- lede: 1–2 sentences, the essential point, plain language, no citations.
- level: basics, core or advanced: how much prior knowledge the topic assumes.
- minutes: honest reading time for the whole lesson, including the example and questions.
- prerequisites: slugs from "Other topics" a reader should learn first, or [].
- goals: 2–4 things the reader can do after the lesson, each a lowercase phrase starting with a verb, no citations.
- idea_md: "The idea in one minute": 2–3 short paragraphs giving the mental model that makes the facts make
  sense, the why behind them. Cite the facts.
- body_md: the full explanation in Markdown with "## " sections (no "# " title). Build from the mental model to
  the details; explain causes and consequences; connect the claims to each other and to practice; use a table or
  list where it genuinely helps. Go as deep as the claims allow, without padding and without repeating idea_md.
  Usually 400–1200 words.
- example: a worked example applying the claims to one concrete hypothetical case.
  format "code" when the topic is about markup, code or configuration (content is the code only; language e.g.
  json, html, python); otherwise "text" (content is Markdown walking through a scenario step by step).
  Put markers «1», «2», … at the end of the lines (code) or sentences (text) that notes explain; notes[i]
  explains marker «i+1» in one or two sentences, citing the claims. title: short. intro_md: one sentence setting
  up the case. try_it_md: one variation for the reader to reason through in their head (one of the questions
  below answers it), or "". If the claims support no sensible example, return content "" and notes [].
- mistakes: 2–5 common mistakes or misconceptions that the claims correct. title: the mistake as a short phrase;
  why_md: why it fails, cited; fix: what to do instead, one sentence. Only mistakes the claims really address.
- questions: 3–6 check-yourself questions for retrieval practice. Prefer applying the knowledge to a new case
  over recalling wording. answer: 1–3 sentences that explain the answer, no [n] markers; claims: the numbers of
  the claims that support it.
- cheatsheet: 1–4 groups for a reference card, each with a label and short items to remember (names,
  thresholds, rules). No citations.
- open_questions: up to 5 questions the lesson needed but the claims don't answer, worth researching.
- disputes: where the claims disagree with each other, one short sentence per disagreement naming both sides and
  citing them, e.g. "A review treats three replicates as the minimum [2]; a benchmark found most tools miss most
  effects at that size [4]." [] when the claims agree."""


CHECK_SCHEMA = obj({
    "issues": _ARR(obj({"quote": S, "problem": enum("misstates_claim", "new_fact", "wrong_citation"),
                        "explanation": S, "replacement": S})),
})

CHECK_PROMPT = """You are a fact checker. Another session wrote the lesson below from the numbered claims, and the
lesson's facts may come only from those claims. You did not write it. Read it sentence by sentence and report every
sentence that breaks the rules:

- misstates_claim: it cites [n] but says more than claim n does: a stronger, broader or more certain version, a
  different number, or a dropped limitation. Agreement with general knowledge does not count; only the claim does.
- wrong_citation: the claim it cites is about something else, while another claim does support it.
- new_fact: it states a fact about the world (a rule, requirement, number, date, behaviour of a product, system or
  people) that no claim gives, cited or not. Explanations, logical consequences of the claims, advice on applying
  them and clearly hypothetical illustrations (example.com, "a shop selling kettles") are fine.

For each issue:
- quote: the offending text copied exactly, character for character, from the lesson (a sentence or the smallest
  span that contains the problem; never text from the field labels).
- replacement: the text to put in its place: a corrected version the claims support, with the right [n], or ""
  to delete it. Keep the style. In code, return code. All replacements are applied together, so write each one for
  the passage as it will read afterwards: it must not repeat a fact the passage, or another replacement, already
  states. When the corrected sentence would only say again what is already there, return "" to delete it. A
  replacement is finished text for the reader: it never mentions the claims, the sources or what they don't say
  ("The claims do not say why"); when nothing supported is left to say, return "".
- explanation: one sentence on what was wrong.
Return no issue for a sentence that is fine. Return an empty list when the lesson is clean.

Claims:
{claims}

Lesson:
{lesson}"""


async def check_lesson(ctx: JobContext, claims_text: str, lede: str, body: str, lesson: dict[str, Any],
                       n_claims: int) -> tuple[str, str, dict[str, Any]]:
    """A second, independent session checks every sentence against the claims; its fixes are applied before
    the lesson is saved. A failed check (not a pause or cancel) still saves the lesson, marked unchecked."""
    o = await ctx.session(CHECK_PROMPT.format(claims=claims_text, lesson=lessons.lesson_text(lede, body, lesson)),
                          structured_profile("lesson_check", CHECK_SCHEMA, max_turns=3, budget=1.5))
    if not ctx.ensure(o, allow_error=True):
        lesson["check"] = {"status": "unchecked", "reason": "the fact check did not finish"}
        return lede, body, lesson
    issues = (o.result.structured_output or {}).get("issues") or []
    lede, body, lesson, record = lessons.apply_check(lede, body, lesson, issues, n_claims)
    lesson["check"] = record
    return lede, body, lesson


def clean_citations(body: str, n: int) -> str:
    return lessons.clean_citations(body, n)


ENC_CHECK_PROMPT = CHECK_PROMPT.replace("a lesson", "an encyclopedia article").replace("the lesson", "the article")


async def encyclopedia_article(ctx: JobContext, t: dict[str, Any]) -> tuple[str, str | None]:
    """A typed page: written to its type and outline, then fact-checked sentence by sentence."""
    from intelligence.services import articles
    conn = ctx.conn
    b = articles.build(conn, t["id"])
    if b is None:
        return "completed", "the page holds no current claims"
    o = await ctx.session(b["prompt"], structured_profile("topic_article", articles.ARTICLE_SCHEMA, max_turns=3,
                                                          budget=2.5))
    ctx.ensure(o)
    lede, body, lesson, research = articles.clean(o.result.structured_output or {}, b)
    if not body:
        raise Interrupted("failed", "the article came back empty")
    c = await ctx.session(ENC_CHECK_PROMPT.format(claims=b["claims_text"], lesson=articles.check_text(lede, body, lesson)),
                          structured_profile("lesson_check", CHECK_SCHEMA, max_turns=3, budget=1.5))
    if ctx.ensure(c, allow_error=True):
        issues = (c.result.structured_output or {}).get("issues") or []
        lede, body, lesson, record = lessons.apply_check(lede, body, lesson, issues, len(b["claims"]))
        lesson["check"] = record
    else:
        lesson["check"] = {"status": "unchecked", "reason": "the fact check did not finish"}
    saved = articles.save(conn, t["id"], b, lede, body, lesson, research, job_id=ctx.id)
    if t["banner_id"] is None and not t["banner_locked"] and outline.gets_banner(conn, t["id"]):
        wiki_svc.enqueue_banner(conn, t["workspace_id"], t["id"], actor="system", parent=ctx.id)
    ctx.update(output={"topic_id": str(t["id"]), **saved, "claims": len(b["claims"]),
                       "check": {k: lesson["check"].get(k) for k in ("status", "issues")}})
    return "completed", None


async def topic_article(ctx: JobContext) -> tuple[str, str | None]:
    conn = ctx.conn
    tid = (ctx.job["input"] or {}).get("topic_id")
    t = conn.execute("SELECT * FROM topic WHERE id = %s", (tid,)).fetchone()
    if t is None:
        raise Interrupted("failed", "topic not found (it may have been merged away)")
    if t["status"] == "redirect":
        return "completed", "the page was merged into another; that page is written instead"
    if t["type_key"]:
        return await encyclopedia_article(ctx, t)
    claims = wiki_svc.topic_claims(conn, t["id"])
    if not claims:
        return "completed", "the topic holds no current claims"
    evid = {r["claim_version_id"]: r["domains"] for r in conn.execute(
        """SELECT e.claim_version_id, string_agg(DISTINCT s.domain, ', ') AS domains FROM evidence_link e
           JOIN source s ON s.id = e.source_id WHERE e.claim_version_id = ANY(%s::uuid[])
           GROUP BY e.claim_version_id""", ([c["version_id"] for c in claims],))}
    claims_text = "\n".join(
        f"[{i + 1}] {c['statement']}"
        + (f" (limitations: {'; '.join(c['limitations'])})" if c["limitations"] else "")
        + (f" (confidence: {c['confidence']})" if c["confidence"] else "")
        + (f" (sources: {evid[c['version_id']]})" if evid.get(c["version_id"]) else "")
        for i, c in enumerate(claims))
    related = conn.execute(
        "SELECT slug, title, summary FROM topic WHERE workspace_id = %s AND kind = 'topic' AND id <> %s "
        "ORDER BY title LIMIT 30", (ctx.ws, t["id"])).fetchall()
    prompt = ARTICLE_PROMPT.format(
        ws_name=ctx.workspace["name"], ws_desc=ctx.workspace["description"], title=t["title"],
        summary=t["summary"] or "(no summary)",
        related=("Other topics (slug: title — summary):\n" + "\n".join(
            f"- {r['slug']}: {r['title']} — {r['summary']}" for r in related) + "\n") if related else "",
        claims=claims_text)
    o = await ctx.session(prompt, structured_profile("topic_article", ARTICLE_SCHEMA, max_turns=3, budget=2.0))
    ctx.ensure(o)
    a = o.result.structured_output or {}
    body = clean_citations(a.get("body_md") or "", len(claims)).strip()
    if not body:
        raise Interrupted("failed", "the article came back empty")
    lesson = lessons.clean_lesson(a, len(claims), {r["slug"]: str(r["id"]) for r in conn.execute(
        "SELECT id, slug FROM topic WHERE workspace_id = %s AND kind = 'topic' AND id <> %s", (ctx.ws, t["id"]))})
    lede = (a.get("lede") or "").strip()
    lede, body, lesson = await check_lesson(ctx, claims_text, lede, body, lesson, len(claims))
    with conn.transaction():
        conn.execute("UPDATE topic_article SET status = 'superseded' WHERE topic_id = %s AND status <> 'superseded'",
                     (t["id"],))
        aid = conn.execute(
            """INSERT INTO topic_article (topic_id, version, lede, body_md, open_questions, claim_version_ids, job_id,
                                         lesson)
               VALUES (%s, (SELECT coalesce(max(version), 0) + 1 FROM topic_article WHERE topic_id = %s),
                       %s, %s, %s, %s::uuid[], %s, %s) RETURNING id, version""",
            (t["id"], t["id"], lede, body, (a.get("open_questions") or [])[:5],
             [str(c["version_id"]) for c in claims], ctx.id, Jsonb(lesson))).fetchone()
        recall = lessons.sync_recall(conn, t["id"])
    if t["banner_id"] is None and not t["banner_locked"] and outline.gets_banner(conn, t["id"]):
        wiki_svc.enqueue_banner(conn, ctx.ws, t["id"], actor="system", parent=ctx.id)
    ctx.update(output={"topic_id": str(t["id"]), "article_id": str(aid["id"]), "version": aid["version"],
                       "claims": len(claims), "questions": len(lesson["questions"]), "recall": recall,
                       "check": {k: lesson["check"].get(k) for k in ("status", "issues")}
                       | {"fixed": len(lesson["check"].get("fixed") or [])}})
    return "completed", None


# --------------------------------------------------------------------------- banner

BANNER_SCHEMA = obj({"motif_brief": S, "alt": S, "svg": S})

BANNER_PROMPT = """You are an illustrator drawing {what}, as SVG.

Style: {style} ({era})
Visual grammar: {brief}

Subject: {title} — {summary}
{lede}
What the page is about (for inspiration only):
{claims}

{motifs} Avoid: any text, letters or numbers; logos or brand marks; human faces;
anything resembling a real chart with data. Make it beautiful and unmistakably in the named style.

Technical rules:
- One <svg> root with viewBox="{viewbox}". {svg_layout} Fill the whole canvas (draw a background).
- Allowed: g, path, rect, circle, ellipse, line, polyline, polygon, defs, linearGradient, radialGradient,
  stop, pattern, clipPath, mask, use, symbol, filter and fe* primitives; presentation attributes.
- Not allowed (they are stripped): text, image, foreignObject, style elements, scripts, external links, CSS
  classes. Reference defs with url(#id) and href="#id" only.
- {detail} Use <pattern> or <use> for repetition.
{retry}
Return JSON: motif_brief (2–3 sentences for the reader, in the third person ("The banner shows…"), never "I": what each main shape stands for in the topic), alt (one sentence of
alt text describing the image), svg (the complete SVG document)."""


IMAGE_PROMPT = """You are an art director writing a prompt for an image model (FLUX) that will paint {what}.

Style: {style} ({era})
Visual grammar: {brief}

Subject: {title} — {summary}
{lede}
What the page is about (for inspiration only):
{claims}

{image_motifs} Then write the prompt.

Prompt rules:
- 60–120 words of plain descriptive English, most important first: start with the medium and technique of the
  style, then the composition, then the motifs, palette, light and texture.
- {image_layout}
- Say how the style's technique (its brushwork, dots, lines or printing) shapes every part of the picture,
  the motifs as well as the background, and describe that surface running into all four corners.
- The model has no negative prompt, so describe only what should be there. Never mention text, letters,
  numbers, captions, signatures, logos, frames or borders, people's faces or living artists: words in a
  prompt tend to appear in the image.
- Do not name the topic's jargon if it would not be visible; describe what is seen.
{retry}
Return JSON: motif_brief (2–3 sentences for the reader, in the third person ("The banner shows…"), never "I":
what each main motif stands for in the topic), alt (one sentence of alt text describing the image),
prompt (the image prompt)."""

IMAGE_SCHEMA = obj({"motif_brief": S, "alt": S, "prompt": S})


@dataclass(frozen=True)
class Canvas:
    """The format a style is drawn in: the wide topic banner, or a small square swatch for the style picker."""
    what: str
    width: int
    height: int
    motifs: str        # how to turn the subject into motifs (SVG)
    image_motifs: str  # the same, for an image prompt
    svg_layout: str
    image_layout: str
    detail: str

    @property
    def viewbox(self) -> str:
        return f"0 0 {self.width} {self.height}"


BANNER = Canvas(
    what="a wide banner for a wiki page", width=1600, height=400,
    motifs="Translate the subject into symbolic or abstract motifs that suit the style: objects, structures, "
           "landscapes,\npatterns or diagrams of the idea.",
    image_motifs="Translate the subject into symbolic or abstract motifs that suit the style: objects, structures, "
                 "landscapes,\npatterns or natural forms that stand for the idea.",
    svg_layout="The banner is shown wide and cropped at the sides on small\n  screens, so keep the focal point "
               "within the central 1000 px.",
    image_layout="The image is a very wide panoramic banner (4:1): describe a horizontal composition with the focal "
                 "point in\n  the centre and the scene continuing to both edges.",
    detail="Aim for rich detail with economical markup: under 60 KB.")

SWATCH = Canvas(
    what="a small square sample of the style for a style picker, where it is shown at about 90 px", width=400,
    height=400,
    motifs="Draw the subject itself: one owl, seen from the front or in profile, large and centred, filling most "
           "of the square, with a simple, bold silhouette and big readable shapes so the owl and the style are "
           "both recognisable when tiny.",
    image_motifs="Paint the subject itself: one owl, large and centred, filling most of the square, with a bold, "
                 "simple silhouette against a plain background, so the owl and the style are both recognisable "
                 "when tiny.",
    svg_layout="The square is shown at about 90 px, so prefer a few large shapes and strong contrast to fine "
               "detail.",
    image_layout="The image is a small square: describe a centred composition with one clear subject and a "
                 "simple background.",
    detail="Keep the markup small: under 20 KB.")

FACT = Canvas(
    what="the picture on a 'fact of the day' card, illustrating one fact", width=1440, height=480,
    motifs="Illustrate this one fact, not the page's whole topic: make the concrete thing, event, place, creature "
           "or discovery it is about the clear centrepiece, so a reader of the fact recognises it in the picture. "
           "Suggest the fact's number, date or amount through the scene (scale, era, quantity), never as writing.",
    image_motifs="Illustrate this one fact, not the page's whole topic: make the concrete thing, event, place, "
                 "creature or discovery it is about the clear centrepiece, so a reader of the fact recognises it "
                 "in the picture. Suggest its number, date or amount through the scene (scale, era, quantity).",
    svg_layout="The picture is a 3:1 strip across the top of a card, shown whole from about 360 to 900 px wide, "
               "so keep one\n  bold centrepiece near the middle and the shapes large enough to read when small.",
    image_layout="The image is a wide 3:1 strip shown at the top of a card, as small as 360 px across: describe "
                 "one bold\n  centrepiece near the middle, with the scene continuing to both edges.",
    detail="Aim for clear detail with economical markup: under 50 KB.")

OWL = {"title": "Owl", "summary": "the owl, the ancient symbol of wisdom and knowledge", "lede": "",
       "claims": "(none: draw the owl)"}


@dataclass
class Drawn:
    svg: str | None
    image: bytes | None
    brief: str
    alt: str
    model: str
    prompt: str | None = None  # the image prompt, for raster banners


def subject_for(conn: psycopg.Connection, t: dict[str, Any]) -> dict[str, str]:
    """What a banner is about: the topic's title, summary, lede and a few claims."""
    art = conn.execute("SELECT lede FROM topic_article WHERE topic_id = %s ORDER BY version DESC LIMIT 1",
                       (t["id"],)).fetchone()
    claims = wiki_svc.topic_claims(conn, t["id"])[:10]
    return {"title": t["title"], "summary": t["summary"] or t.get("gap_reason") or "",
            "lede": (art or {}).get("lede") or "",
            "claims": "\n".join(f"- {c['statement'][:200]}" for c in claims) or "(no claims yet)"}


async def draw_banner(session: Callable[[str, Any], Awaitable[Any]], ensure: Callable[[Any], Any],
                      style: banner_styles.Style, subject: dict[str, str], canvas: Canvas = BANNER) -> Drawn:
    """Have Claude draw ``style`` as SVG, or write a prompt the image model paints. Raises Interrupted."""
    from intelligence.runtime.claude_runtime import DEFAULT_MODEL

    raster = style.renderer == "image"
    if raster and banner_styles.image_renderer() is None:
        raise Interrupted("failed", f"{style.name} needs an image model, which is not installed")
    template, schema = (IMAGE_PROMPT, IMAGE_SCHEMA) if raster else (BANNER_PROMPT, BANNER_SCHEMA)
    retry, out = "", {}
    for _attempt in range(2):
        prompt = template.format(style=style.name, era=style.era, brief=style.brief, retry=retry, what=canvas.what,
                                 motifs=canvas.motifs, image_motifs=canvas.image_motifs, viewbox=canvas.viewbox,
                                 svg_layout=canvas.svg_layout, image_layout=canvas.image_layout,
                                 detail=canvas.detail, **subject)
        o = await session(prompt, structured_profile("topic_banner", schema, max_turns=3, budget=1.5))
        ensure(o)
        out = o.result.structured_output or {}
        brief = (out.get("motif_brief") or "")[:1000]
        alt = (out.get("alt") or f"{style.name} banner for {subject['title']}")[:300]
        try:
            if not raster:
                svg = banners.sanitize_svg(out.get("svg") or "", canvas.viewbox)
                return Drawn(svg, None, brief, alt, DEFAULT_MODEL)
            text = (out.get("prompt") or "").strip()
            if len(text) < 40:
                raise image_render.RenderFailed("the image prompt was empty or too short")
            png = await anyio.to_thread.run_sync(image_render.render, text[:2000], random.randrange(2**31),
                                                 canvas.width, canvas.height)
            webp = image_render.encode(png, (canvas.width, canvas.height))
            return Drawn(None, webp, brief, alt, f"{DEFAULT_MODEL} + {image_render.NAME}", text)
        except (SvgRejected, image_render.RenderFailed) as e:
            retry = f"\nYour previous attempt was rejected: {e}. Fix that and follow the rules exactly.\n"
    raise Interrupted("failed", f"the {'painting' if raster else 'drawing'} was rejected twice: {retry.strip()}")


async def topic_banner(ctx: JobContext) -> tuple[str, str | None]:
    conn, inp = ctx.conn, ctx.job["input"] or {}
    t = conn.execute("SELECT * FROM topic WHERE id = %s AND workspace_id = %s",
                     (inp.get("topic_id"), ctx.ws)).fetchone()
    if t is None:
        raise Interrupted("failed", "topic not found")
    if not inp.get("requested", True) and not outline.gets_banner(conn, t["id"]):
        return "completed", "this page no longer has pages under it and nobody asked for a banner, so none was drawn"
    excluded = (ctx.workspace.get("config") or {}).get("banner_styles_excluded") or []
    style = banner_styles.BY_KEY.get(inp.get("style_key") or "") \
        or banner_styles.pick(banners.recent_styles(conn, t["id"]), excluded,
                              in_use=banners.styles_in_use(conn, ctx.ws, t["id"]))
    d = await draw_banner(ctx.session, ctx.ensure, style, subject_for(conn, t))
    bid = banners.store(conn, t["id"], style_key=style.key, svg=d.svg, image=d.image, prompt=d.prompt,
                        brief=d.brief, alt=d.alt, model=d.model, job_id=ctx.id)
    ctx.update(output={"topic_id": str(t["id"]), "banner_id": str(bid), "style": style.key,
                       "renderer": style.renderer, "bytes": len(d.svg or d.image or b"")}
               | ({"image_prompt": d.prompt} if d.prompt else {}))
    return "completed", None
