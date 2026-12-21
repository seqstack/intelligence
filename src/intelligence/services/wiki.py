"""Wiki: topics that organise reviewed claims into readable, cited pages.

* Topics and their claim assignments are proposed by the wiki_organize job; the
  owner can rename topics, create them, and assign claims. Owner choices are never
  overridden by the agent.
* An article is written only from a topic's current claims and cites them by
  number; it records the exact claim versions it used. When one of those claims
  changes, or the topic gains claims, the article becomes stale.
* Gaps are topics of kind 'gap': things the knowledge base should cover but does not.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from intelligence.db import repo
from intelligence.db.repo import audit
from intelligence.services import GateError, outline

ORGANIZE_DEBOUNCE = timedelta(minutes=3)


def slugify(text: str) -> str:
    s = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")[:60] or "topic"


CURRENT_CLAIMS = """SELECT DISTINCT ON (cv.claim_id) cv.claim_id, cv.id AS version_id, cv.version, cv.statement,
                          cv.status, cv.confidence, cv.limitations, cv.recorded_at
                   FROM claim_version cv JOIN claim c ON c.id = cv.claim_id
                   WHERE c.workspace_id = %(ws)s ORDER BY cv.claim_id, cv.version DESC"""


def current_claims(conn: psycopg.Connection, ws: str) -> list[dict[str, Any]]:
    return [r for r in conn.execute(CURRENT_CLAIMS, {"ws": ws}) if r["status"] in ("provisional", "reviewed")]


def topic_claims(conn: psycopg.Connection, topic_id: UUID) -> list[dict[str, Any]]:
    """Current, active versions of the claims assigned to a topic, oldest assignment first."""
    return conn.execute(
        """SELECT cur.*, ct.assigned_by FROM claim_topic ct
           JOIN LATERAL (SELECT cv.claim_id, cv.id AS version_id, cv.version, cv.statement, cv.status,
                                cv.confidence, cv.limitations, cv.recorded_at
                         FROM claim_version cv WHERE cv.claim_id = ct.claim_id
                         ORDER BY cv.version DESC LIMIT 1) cur ON true
           WHERE ct.topic_id = %s AND cur.status IN ('provisional', 'reviewed')
           ORDER BY ct.created_at, cur.recorded_at""", (topic_id,)).fetchall()


# --------------------------------------------------------------------------- reading

def encyclopedia_live(conn: psycopg.Connection) -> bool:
    return bool(conn.execute("SELECT 1 FROM topic WHERE type_key IS NOT NULL AND status = 'live' LIMIT 1").fetchone())


# A gap's latest research run: one started from the gap (input topic_id), or, for runs started before that link
# existed, one whose prompt is the gap's "Research: <title>".
GAP_RESEARCH = """LEFT JOIN LATERAL (
               SELECT jsonb_build_object('id', j.id, 'status', j.status, 'created_at', j.created_at,
                          'pending', (SELECT count(*) FROM finding f WHERE f.job_id = j.id
                                      AND f.review_status = 'staged' AND f.duplicate_of IS NULL),
                          'published', (SELECT count(*) FROM finding f WHERE f.job_id = j.id
                                        AND f.review_status = 'accepted')) AS research
               FROM research_job j WHERE t.kind = 'gap' AND j.kind = 'research' AND j.status <> 'cancelled'
                 AND (j.input->>'topic_id' = t.id::text
                      OR (j.workspace_id = t.workspace_id AND starts_with(j.prompt, 'Research: ' || t.title)))
               ORDER BY j.created_at DESC LIMIT 1) gr ON true"""

PAGE_ROWS = """SELECT t.id, t.slug, t.title, t.summary, t.kind, t.gap_reason, t.parent_id, t.position, t.workspace_id,
                  t.banner_id, t.type_key, pt.name AS type_name,
                  EXISTS (SELECT 1 FROM research_job j WHERE j.kind = 'topic_banner' AND j.input->>'topic_id' = t.id::text
                          AND j.status IN ('queued','running','paused')) AS drawing,
                  t.banner_locked, t.updated_at, a.lede, a.status AS article_status, a.created_at AS article_at,
                  a.lesson->>'level' AS level, (a.lesson->>'minutes')::int AS minutes,
                  a.lesson->'prerequisites' AS needs,
                  EXISTS (SELECT 1 FROM topic_progress p WHERE p.topic_id = t.id) AS learned,
                  (SELECT count(*) FROM claim_topic ct JOIN LATERAL (
                       SELECT status FROM claim_version cv WHERE cv.claim_id = ct.claim_id
                       ORDER BY version DESC LIMIT 1) s ON true
                   WHERE ct.topic_id = t.id AND s.status IN ('provisional','reviewed')) AS claim_count, gr.research
           FROM topic t LEFT JOIN page_type pt ON pt.key = t.type_key
           LEFT JOIN LATERAL (SELECT lede, status, created_at, lesson FROM topic_article ta WHERE ta.topic_id = t.id
                              ORDER BY version DESC LIMIT 1) a ON true
           """ + GAP_RESEARCH


def subject_book(rows: list[dict[str, Any]], main: set[Any], own: set[Any]) -> list[dict[str, Any]]:
    """A subject's book opens on its main pages: the topmost of them become chapters, wherever they sit in the
    encyclopedia, and pages above them that hold none of the subject's claims are left out unless other pages of
    the subject sit under them. So "Wine" above "Jura wine" doesn't turn a subject on wine regions into one chapter;
    the whole tree is in Whole encyclopedia and in each page's trail."""
    by = {r["id"]: r for r in rows}

    def above(k: Any) -> list[Any]:
        chain: list[Any] = []
        while (k := by.get(k, {}).get("parent_id")) in by and k not in chain:
            chain.append(k)
        return chain
    tops = {k for k in main if k in by and not any(a in main for a in above(k))}
    out = [{**r, "parent_id": None} if r["id"] in tops else r for r in rows]
    kids: dict[Any, list[Any]] = {}
    for r in out:
        if r["parent_id"] in by:
            kids.setdefault(r["parent_id"], []).append(r["id"])

    def holds(k: Any, depth: int = 0) -> bool:
        return k in own or k in main or depth < 12 and any(holds(x, depth + 1) for x in kids.get(k, []))
    return [r for r in out if holds(r["id"])]


def list_encyclopedia(conn: psycopg.Connection, ws: str, q: str | None = None, everything: bool = False
                      ) -> dict[str, Any]:
    """A subject's way into the encyclopedia: its main pages, the pages that hold its claims and those above them,
    as a book. ``everything`` shows the whole encyclopedia; a search always covers all of it, marking which pages
    belong to this subject."""
    from intelligence.services import encyclopedia as enc
    mine = {p["id"] for p in enc.subject_pages(conn, ws)}
    rows = conn.execute(PAGE_ROWS + " WHERE t.kind = 'topic' AND t.type_key IS NOT NULL AND t.status = 'live'"
                        " ORDER BY t.created_at, t.title").fetchall()
    main = {r["topic_id"]: r["position"] for r in conn.execute(
        "SELECT topic_id, position FROM subject_page WHERE workspace_id = %s AND role = 'main'", (ws,))}
    for r in rows:
        r["mine"] = r["id"] in mine
        r["main"] = r["id"] in main
        if r["id"] in main:  # the subject's main pages open its book
            r["position"] = -1000 + main[r["id"]]
    shown = rows if everything else subject_book([r for r in rows if r["mine"]], set(main), {
        r["topic_id"] for r in conn.execute(
            """SELECT DISTINCT ct.topic_id FROM claim_topic ct JOIN claim c ON c.id = ct.claim_id
               WHERE c.workspace_id = %s""", (ws,))})
    pages = outline.in_order(shown)
    gaps = conn.execute(PAGE_ROWS + " WHERE t.kind = 'gap' AND t.workspace_id = %s ORDER BY t.created_at",
                        (ws,)).fetchall()
    if q:
        hits = {r["id"] for r in conn.execute(
            """SELECT t.id FROM topic t LEFT JOIN LATERAL (SELECT lede FROM topic_article a WHERE a.topic_id = t.id
                                                         ORDER BY version DESC LIMIT 1) a ON true
               WHERE t.status = 'live' AND (t.kind = 'gap' AND t.workspace_id = %(ws)s OR t.type_key IS NOT NULL)
               AND (t.title ILIKE '%%' || %(q)s || '%%' OR t.summary ILIKE '%%' || %(q)s || '%%'
                    OR a.lede ILIKE '%%' || %(q)s || '%%' OR t.title %% %(q)s)""", {"ws": ws, "q": q})}
        name = {p["id"]: p["title"] for p in rows}
        pages = sorted([{**p, "under": name.get(p["parent_id"])} for p in outline.in_order(rows) if p["id"] in hits],
                       key=lambda p: not p["mine"])
        gaps = [g for g in gaps if g["id"] in hits]
    total = len(current_claims(conn, ws))
    placed = conn.execute(
        """SELECT count(DISTINCT ct.claim_id) n FROM claim_topic ct JOIN topic t ON t.id = ct.topic_id
           JOIN claim c ON c.id = ct.claim_id WHERE c.workspace_id = %s AND t.status = 'live'
           AND t.type_key IS NOT NULL""", (ws,)).fetchone()["n"]
    pending = conn.execute(
        """SELECT kind, count(*) n FROM research_job WHERE
           kind IN ('wiki_organize','topic_article','topic_banner','wiki_rebuild','article_batch')
           AND status IN ('queued','running','paused') AND (workspace_id = %s OR kind IN ('wiki_rebuild','article_batch'))
           GROUP BY kind""", (ws,)).fetchall()
    return {"encyclopedia": True, "topics": pages, "gaps": gaps, "everything": everything,
            "pages_total": len(rows), "pages_mine": len(mine),
            "claims_total": total, "claims_unassigned": max(total - placed, 0),
            "pending": {r["kind"]: r["n"] for r in pending},
            "organize_at": conn.execute(
                """SELECT min(run_after) AS t FROM research_job WHERE kind = 'wiki_organize'
                   AND status = 'queued' AND run_after > now()""").fetchone()["t"],
            "recall_due": conn.execute(
                """SELECT count(*) n FROM recall_item r JOIN topic t ON t.id = r.topic_id
                   JOIN claim_topic ct ON ct.topic_id = t.id JOIN claim c ON c.id = ct.claim_id
                   WHERE c.workspace_id = %s AND NOT r.retired AND r.due_at <= now()""", (ws,)).fetchone()["n"]}


def list_wiki(conn: psycopg.Connection, ws: str, q: str | None = None, everything: bool = False) -> dict[str, Any]:
    """Every page in reading order (chapter by chapter), and the gaps. ``q`` narrows it to the pages that match."""
    if encyclopedia_live(conn):
        return list_encyclopedia(conn, ws, q, everything)
    topics = conn.execute(
        """SELECT t.id, t.slug, t.title, t.summary, t.kind, t.gap_reason, t.parent_id, t.position,
                  t.banner_id,
                  EXISTS (SELECT 1 FROM research_job j WHERE j.kind = 'topic_banner' AND j.input->>'topic_id' = t.id::text
                          AND j.status IN ('queued','running','paused')) AS drawing,
                  t.banner_locked, t.updated_at, a.lede, a.status AS article_status, a.created_at AS article_at,
                  a.lesson->>'level' AS level, (a.lesson->>'minutes')::int AS minutes,
                  a.lesson->'prerequisites' AS needs,
                  EXISTS (SELECT 1 FROM topic_progress p WHERE p.topic_id = t.id) AS learned,
                  (SELECT count(*) FROM claim_topic ct JOIN LATERAL (
                       SELECT status FROM claim_version cv WHERE cv.claim_id = ct.claim_id
                       ORDER BY version DESC LIMIT 1) s ON true
                   WHERE ct.topic_id = t.id AND s.status IN ('provisional','reviewed')) AS claim_count, gr.research
           FROM topic t
           LEFT JOIN LATERAL (SELECT lede, status, created_at, lesson FROM topic_article ta WHERE ta.topic_id = t.id
                              ORDER BY version DESC LIMIT 1) a ON true
           """ + GAP_RESEARCH + """
           WHERE t.workspace_id = %s AND t.status = 'live' ORDER BY t.created_at, t.title""", (ws,)).fetchall()
    pages = outline.in_order([t for t in topics if t["kind"] == "topic"])
    gaps = [t for t in topics if t["kind"] == "gap"]
    if q:
        hits = {r["id"] for r in conn.execute(
            """SELECT id FROM topic WHERE workspace_id = %(ws)s AND (title ILIKE '%%' || %(q)s || '%%'
               OR summary ILIKE '%%' || %(q)s || '%%' OR title %% %(q)s)""", {"ws": ws, "q": q})}
        name = {p["id"]: p["title"] for p in pages}
        pages = [{**p, "under": name.get(p["parent_id"])} for p in pages if p["id"] in hits]
        gaps = [g for g in gaps if g["id"] in hits]
    assigned = conn.execute(
        """SELECT count(DISTINCT ct.claim_id) n FROM claim_topic ct JOIN topic t ON t.id = ct.topic_id
           WHERE t.workspace_id = %s""", (ws,)).fetchone()["n"]
    total = len(current_claims(conn, ws))
    pending = conn.execute(
        """SELECT kind, count(*) n FROM research_job WHERE workspace_id = %s
           AND kind IN ('wiki_organize','topic_article','topic_banner') AND status IN ('queued','running','paused')
           GROUP BY kind""", (ws,)).fetchall()
    return {"topics": pages, "gaps": gaps,
            "claims_total": total, "claims_unassigned": max(total - assigned, 0),
            "pending": {r["kind"]: r["n"] for r in pending},
            # When the next organize starts, if it is still waiting out the debounce.
            "organize_at": conn.execute(
                """SELECT min(run_after) AS t FROM research_job WHERE workspace_id = %s AND kind = 'wiki_organize'
                   AND status = 'queued' AND run_after > now()""", (ws,)).fetchone()["t"],
            "recall_due": conn.execute(
                """SELECT count(*) n FROM recall_item r JOIN topic t ON t.id = r.topic_id
                   WHERE t.workspace_id = %s AND NOT r.retired AND r.due_at <= now()""", (ws,)).fetchone()["n"]}


def encyclopedia_view(conn: psycopg.Connection, t: dict[str, Any]) -> dict[str, Any]:
    """What a typed page adds: its type, outline with subpages, categories, see-also, subjects and children."""
    from intelligence.services import articles
    from intelligence.services import encyclopedia as enc
    ty = enc.get_type(conn, t["type_key"])
    out = enc.outline_of(t)
    subs = {str(r["id"]): r for r in conn.execute(
        "SELECT id, title, status FROM topic WHERE id = ANY(%s::uuid[])",
        ([s["page_id"] for s in out if s.get("page_id")],))}
    see = conn.execute(
        """SELECT t.id, t.title, t.summary, pt.name AS type_name FROM topic_link l JOIN topic t ON t.id = l.to_id
           LEFT JOIN page_type pt ON pt.key = t.type_key
           WHERE l.from_id = %s AND t.status = %s ORDER BY t.title""", (t["id"], t["status"])).fetchall()
    kids = conn.execute(
        """SELECT t.id, t.title, t.summary, pt.name AS type_name, a.lede,
                  (SELECT count(*) FROM topic g WHERE g.parent_id = t.id AND g.kind = 'topic'
                   AND g.status = t.status) AS pages_under
           FROM topic t LEFT JOIN page_type pt ON pt.key = t.type_key
           LEFT JOIN LATERAL (SELECT lede FROM topic_article x WHERE x.topic_id = t.id
                              ORDER BY version DESC LIMIT 1) a ON true
           WHERE t.parent_id = %s AND t.kind = 'topic' AND t.status = %s ORDER BY t.position NULLS LAST, t.title""",
        (t["id"], t["status"])).fetchall()
    subjects = conn.execute(
        """SELECT w.id, w.name, count(DISTINCT ct.claim_id) AS claims FROM claim_topic ct
           JOIN claim c ON c.id = ct.claim_id JOIN workspace w ON w.id = c.workspace_id
           WHERE ct.topic_id = %s GROUP BY w.id, w.name ORDER BY claims DESC""", (t["id"],)).fetchall()
    return {"type": {k: ty[k] for k in ("key", "name", "purpose", "infobox", "blocks", "builtin")},
            "outline": [{"heading": s["heading"], "page": {"id": s["page_id"], "title": subs[s["page_id"]]["title"]}
                         if s.get("page_id") in subs else None} for s in out],
            "categories": [r["category"] for r in conn.execute(
                "SELECT category FROM topic_category WHERE topic_id = %s ORDER BY category", (t["id"],))],
            "see_also": see, "children": kids, "subjects": subjects,
            "writable_claims": len(articles.article_claims(conn, t["id"])),
            "fields": [{"field": r["field"], "claim_id": r["claim_id"]} for r in conn.execute(
                "SELECT field, claim_id FROM claim_topic WHERE topic_id = %s AND field IS NOT NULL", (t["id"],))]}


def get_topic(conn: psycopg.Connection, topic_id: UUID) -> dict[str, Any] | None:
    t = conn.execute("SELECT * FROM topic WHERE id = %s", (topic_id,)).fetchone()
    if t is None:
        return None
    if t["status"] == "redirect" and t["redirect_to"]:
        from intelligence.services import encyclopedia as enc
        to = enc.resolve(conn, t["id"])
        new = conn.execute("SELECT id, title FROM topic WHERE id = %s", (to,)).fetchone()
        old_versions = conn.execute("SELECT version, created_at FROM topic_article WHERE topic_id = %s "
                                    "ORDER BY version DESC", (topic_id,)).fetchall()
        return {"id": t["id"], "title": t["title"], "redirect": {"to": new["id"], "title": new["title"],
                                                                 "reason": t["redirect_reason"]},
                "versions": old_versions}
    claims = topic_claims(conn, topic_id)
    art = conn.execute("SELECT * FROM topic_article WHERE topic_id = %s ORDER BY version DESC LIMIT 1",
                       (topic_id,)).fetchone()
    if art:
        cited = {r["id"]: r for r in conn.execute(
            """SELECT cv.id, cv.claim_id, cv.version, cv.statement, cv.status, cv.confidence, cv.limitations,
                      (SELECT max(version) FROM claim_version x WHERE x.claim_id = cv.claim_id) AS latest,
                      (SELECT json_agg(json_build_object('url', s.url, 'domain', s.domain, 'relation', e.relation))
                       FROM evidence_link e JOIN source s ON s.id = e.source_id
                       WHERE e.claim_version_id = cv.id) AS sources
               FROM claim_version cv WHERE cv.id = ANY(%s::uuid[])""", (art["claim_version_ids"],))}
        art["citations"] = [{"n": i + 1, **cited[v], "changed": cited[v]["latest"] != cited[v]["version"]}
                            for i, v in enumerate(art["claim_version_ids"]) if v in cited]
        from intelligence.services import flags
        open_flags = flags.open_by_claim(conn, [c["claim_id"] for c in art["citations"]])
        for c in art["citations"]:
            c["flag"] = open_flags.get(str(c["claim_id"]))
    banner = conn.execute("SELECT id, style_key, renderer, alt, brief, prompt, model, created_at FROM topic_banner "
                          "WHERE id = %s", (t["banner_id"],)).fetchone() if t["banner_id"] else None
    from intelligence.services import library
    skill_work = library.for_topic(conn, topic_id)  # the skills a reader can run here, best first
    trail: list[dict[str, Any]] = []  # the pages above this one, the chapter first
    up = t["parent_id"]
    while up and len(trail) < outline.LEVELS:
        p = conn.execute("SELECT id, title, parent_id, banner_id FROM topic WHERE id = %s", (up,)).fetchone()
        trail.insert(0, p)
        up = p["parent_id"]
    related = conn.execute(
        """SELECT t2.id, t2.title, count(*) AS shared FROM claim_topic a
           JOIN claim_topic b ON b.claim_id = a.claim_id AND b.topic_id <> a.topic_id
           JOIN topic t2 ON t2.id = b.topic_id WHERE a.topic_id = %s AND t2.status = %s
           GROUP BY t2.id, t2.title ORDER BY shared DESC LIMIT 6""", (topic_id, t["status"])).fetchall()
    jobs = conn.execute(
        """SELECT id, kind, status, created_at FROM research_job WHERE kind IN ('topic_article','topic_banner')
           AND input->>'topic_id' = %s AND status IN ('queued','running','paused') ORDER BY created_at""",
        (str(topic_id),)).fetchall()
    from intelligence.services import lessons
    from intelligence.services.banners import history
    lesson = (art or {}).get("lesson") or {}
    prereqs = conn.execute(
        """SELECT t.id, t.title, p.learned_at IS NOT NULL AS learned FROM topic t
           LEFT JOIN topic_progress p ON p.topic_id = t.id WHERE t.id = ANY(%s::uuid[])
           AND (t.workspace_id = %s OR t.type_key IS NOT NULL)""",
        (lesson.get("prerequisites") or [], t["workspace_id"])).fetchall()
    rated = lessons.ratings(conn, topic_id)
    for q in lesson.get("questions") or []:
        q["last_result"] = rated.get(q["q"])
    learned = conn.execute("SELECT learned_at FROM topic_progress WHERE topic_id = %s", (topic_id,)).fetchone()
    recall = lessons.due(conn, t["workspace_id"], limit=0)
    return {**t, "claims": claims, "article": art, "banner": banner, "banners": history(conn, topic_id),
            "gets_banner": outline.gets_banner(conn, topic_id), "skills": skill_work.pop("skills"),
            "skill_work": skill_work, "trail": trail, "related": related, "pending_jobs": jobs,
            "learned_at": learned["learned_at"] if learned else None, "path": lessons.learning_path(conn, t),
            "prerequisites": prereqs, "research": lessons.research_for_topic(conn, topic_id),
            "recall": {k: recall[k] for k in ("due", "tomorrow", "total", "next_at")},
            **({"encyclopedia": encyclopedia_view(conn, t)} if t["type_key"] else {}),
            **({"gap_research": conn.execute(f"SELECT gr.research FROM topic t {GAP_RESEARCH} WHERE t.id = %s",
                                             (topic_id,)).fetchone()["research"]} if t["kind"] == "gap" else {})}


def search_topics(conn: psycopg.Connection, ws: str, q: str, limit: int = 8) -> list[dict[str, Any]]:
    return conn.execute(
        """SELECT t.id, t.title, t.summary, t.kind, t.banner_id FROM topic t
           LEFT JOIN LATERAL (SELECT body_md, lede FROM topic_article a WHERE a.topic_id = t.id
                              ORDER BY version DESC LIMIT 1) a ON true
           WHERE t.workspace_id = %(ws)s AND (t.title ILIKE '%%' || %(q)s || '%%' OR t.summary ILIKE '%%' || %(q)s || '%%'
                 OR a.body_md ILIKE '%%' || %(q)s || '%%' OR t.title %% %(q)s)
           ORDER BY similarity(t.title, %(q)s) DESC LIMIT %(n)s""", {"ws": ws, "q": q, "n": limit}).fetchall()


# --------------------------------------------------------------------------- staleness and scheduling

def article_needs_update(conn: psycopg.Connection, topic_id: UUID) -> bool:
    if conn.execute("SELECT type_key FROM topic WHERE id = %s", (topic_id,)).fetchone()["type_key"]:
        from intelligence.services import articles
        return articles.needs_update(conn, topic_id)
    art = conn.execute("SELECT claim_version_ids, status FROM topic_article WHERE topic_id = %s "
                       "ORDER BY version DESC LIMIT 1", (topic_id,)).fetchone()
    current = {c["version_id"] for c in topic_claims(conn, topic_id)}
    if art is None:
        return bool(current)
    return art["status"] == "stale" or set(art["claim_version_ids"]) != current


def mark_stale(conn: psycopg.Connection, claim_id: UUID) -> int:
    """Articles citing any version of this claim (or about a topic holding it) become stale."""
    return conn.execute(
        """UPDATE topic_article a SET status = 'stale' WHERE a.status = 'current' AND (
               a.claim_version_ids && ARRAY(SELECT id FROM claim_version WHERE claim_id = %(c)s)
               OR a.topic_id IN (SELECT topic_id FROM claim_topic WHERE claim_id = %(c)s))""",
        {"c": claim_id}).rowcount


def auto_enabled(conn: psycopg.Connection, ws: str) -> bool:
    row = conn.execute("SELECT config FROM workspace WHERE id = %s", (ws,)).fetchone()
    return bool(row) and (row["config"] or {}).get("auto_wiki", True) is not False


def schedule_organize(conn: psycopg.Connection, ws: str, *, reason: str, actor: str = "system",
                      delay: timedelta = ORGANIZE_DEBOUNCE) -> UUID | None:
    """Queue one organize job, debounced: a queued one absorbs further changes."""
    existing = conn.execute("SELECT id FROM research_job WHERE workspace_id = %s AND kind = 'wiki_organize' "
                            "AND status IN ('queued','paused') LIMIT 1", (ws,)).fetchone()
    if existing:
        if not delay:  # an explicit request skips the debounce wait
            conn.execute("UPDATE research_job SET run_after = least(run_after, now()) WHERE id = %s AND status = 'queued'",
                         (existing["id"],))
        return existing["id"]
    jid = repo.enqueue_job(conn, ws, f"Organise the wiki ({reason})", kind="wiki_organize",
                           title="Organise wiki", input={"reason": reason}, actor=actor)
    if delay:
        conn.execute("UPDATE research_job SET run_after = %s WHERE id = %s", (datetime.now(UTC) + delay, jid))
    return jid


def on_claim_changed(conn: psycopg.Connection, ws: str, claim_id: UUID, reason: str) -> None:
    mark_stale(conn, claim_id)
    if auto_enabled(conn, ws):
        schedule_organize(conn, ws, reason=reason)


def enqueue_article(conn: psycopg.Connection, ws: str, topic_id: UUID, *, actor: str = "owner",
                    parent: UUID | None = None) -> UUID:
    t = conn.execute("SELECT title FROM topic WHERE id = %s", (topic_id,)).fetchone()
    if t is None:
        raise GateError("topic not found")
    busy = conn.execute("SELECT id FROM research_job WHERE kind = 'topic_article' AND input->>'topic_id' = %s "
                        "AND status IN ('queued','running','paused') LIMIT 1", (str(topic_id),)).fetchone()
    if busy:
        return busy["id"]
    return repo.enqueue_job(conn, ws, f"Write the article for {t['title']}", kind="topic_article",
                            title=f"Article: {t['title']}"[:200], parent_job_id=parent,
                            input={"topic_id": str(topic_id)}, actor=actor)


def enqueue_banner(conn: psycopg.Connection, ws: str, topic_id: UUID, *, style_key: str | None = None,
                   actor: str = "owner", parent: UUID | None = None, force: bool = False) -> UUID:
    """Draw a banner. The owner can ask for one on any page; the system only does where a page gets one by itself."""
    t = conn.execute("SELECT title, kind, banner_locked FROM topic WHERE id = %s AND workspace_id = %s",
                     (topic_id, ws)).fetchone()
    if t is None:
        raise GateError("topic not found")
    if t["banner_locked"] and not force:
        raise GateError("the banner is locked; unlock it to generate a new one")
    if t["kind"] != "topic":
        raise GateError("a subject that isn't covered yet has no page to put a banner on")
    from intelligence.services.banner_styles import BY_KEY, available
    if style_key and style_key not in {s.key for s in available()}:
        raise GateError(f"style not available: {style_key}" if style_key in BY_KEY else "unknown style")
    busy = conn.execute("SELECT id FROM research_job WHERE kind = 'topic_banner' AND input->>'topic_id' = %s "
                        "AND status IN ('queued','running') LIMIT 1", (str(topic_id),)).fetchone()
    if busy:
        return busy["id"]
    return repo.enqueue_job(conn, ws, f"Draw a banner for {t['title']}", kind="topic_banner",
                            title=f"Banner: {t['title']}"[:200], parent_job_id=parent,
                            input={"topic_id": str(topic_id), "style_key": style_key,
                                   "requested": actor == "owner"}, actor=actor)


# --------------------------------------------------------------------------- owner edits

def create_topic(conn: psycopg.Connection, ws: str, title: str, summary: str = "", *,
                 parent_id: UUID | None = None, actor: str = "owner", type_key: str | None = None) -> UUID:
    if not title.strip():
        raise GateError("a topic needs a title")
    if type_key or encyclopedia_live(conn):
        from intelligence.services import encyclopedia as enc
        tid = enc.create_page(conn, ws, title.strip(), type_key or "concept", summary=summary, parent_id=parent_id,
                              status="live", actor=actor, owner=True)
        enc.tidy(conn)
        return tid
    base = slugify(title)
    slug, i = base, 2
    while conn.execute("SELECT 1 FROM topic WHERE workspace_id = %s AND slug = %s", (ws, slug)).fetchone():
        slug, i = f"{base}-{i}", i + 1
    tid = conn.execute(
        """INSERT INTO topic (workspace_id, slug, title, summary, parent_id, edited_by_owner)
           VALUES (%s,%s,%s,%s,%s,true) RETURNING id""", (ws, slug, title.strip(), summary, parent_id)
    ).fetchone()["id"]
    outline.tidy(conn, ws)
    audit(conn, actor, "topic.created", "topic", tid, title=title)
    return tid


def update_topic(conn: psycopg.Connection, topic_id: UUID, *, title: str | None = None,
                 summary: str | None = None, parent_id: UUID | None | str = "keep", actor: str = "owner",
                 type_key: str | None = None, categories: list[str] | None = None) -> None:
    t = conn.execute("SELECT * FROM topic WHERE id = %s", (topic_id,)).fetchone()
    if t is None:
        raise GateError("topic not found")
    if parent_id not in ("keep", None) and str(parent_id) == str(topic_id):
        raise GateError("a topic cannot be its own parent")
    if t["type_key"]:
        from intelligence.services import encyclopedia as enc
        if type_key and type_key != t["type_key"]:
            if not conn.execute("SELECT 1 FROM page_type WHERE key = %s", (type_key,)).fetchone():
                raise GateError("unknown page type")
            conn.execute("UPDATE topic SET type_key = %s WHERE id = %s", (type_key, topic_id))
            conn.execute("UPDATE topic_article SET status = 'stale' WHERE topic_id = %s AND status = 'current'",
                         (topic_id,))
        if title and title.strip() != t["title"]:
            conn.execute("UPDATE topic SET slug = %s WHERE id = %s",
                         (enc.unique_slug(conn, title, exclude=topic_id), topic_id))
        if categories is not None:
            conn.execute("DELETE FROM topic_category WHERE topic_id = %s", (topic_id,))
            for cat in categories:
                if cat.strip():
                    conn.execute("INSERT INTO topic_category VALUES (%s,%s) ON CONFLICT DO NOTHING",
                                 (topic_id, " ".join(cat.split())[:80]))
    conn.execute(
        """UPDATE topic SET title = coalesce(%s, title), summary = coalesce(%s, summary),
               parent_id = CASE WHEN %s THEN parent_id ELSE %s::uuid END,
               kind = 'topic', edited_by_owner = true, updated_at = now() WHERE id = %s""",
        (title, summary, parent_id == "keep", None if parent_id == "keep" else parent_id, topic_id))
    if t["type_key"]:
        from intelligence.services import encyclopedia as enc
        enc.tidy(conn, "draft" if t["status"] == "draft" else "live")
    else:
        outline.tidy(conn, t["workspace_id"])
    audit(conn, actor, "topic.edited", "topic", topic_id, title=title, summary=summary)


def assign_claim(conn: psycopg.Connection, topic_id: UUID, claim_id: UUID, *, remove: bool = False,
                 actor: str = "owner") -> None:
    """Owner assignment. Removing records an owner 'no' so the agent does not re-add it."""
    t = conn.execute("SELECT workspace_id FROM topic WHERE id = %s", (topic_id,)).fetchone()
    c = conn.execute("SELECT workspace_id FROM claim WHERE id = %s", (claim_id,)).fetchone()
    if t is None or c is None or t["workspace_id"] != c["workspace_id"]:
        raise GateError("topic and claim must exist in the same workspace")
    with conn.transaction():
        conn.execute("DELETE FROM claim_topic WHERE claim_id = %s AND topic_id = %s", (claim_id, topic_id))
        if remove:
            conn.execute(
                """UPDATE workspace SET config = jsonb_set(config, '{wiki_exclusions}',
                       coalesce(config->'wiki_exclusions', '[]'::jsonb) || to_jsonb(%s::text)) WHERE id = %s""",
                (f"{claim_id}:{topic_id}", t["workspace_id"]))
        else:
            conn.execute("INSERT INTO claim_topic (claim_id, topic_id, assigned_by) VALUES (%s,%s,'owner')",
                         (claim_id, topic_id))
        conn.execute("UPDATE topic_article SET status = 'stale' WHERE topic_id = %s AND status = 'current'",
                     (topic_id,))
    audit(conn, actor, "topic.claim_removed" if remove else "topic.claim_assigned", "topic", topic_id,
          claim_id=str(claim_id))


def delete_topic(conn: psycopg.Connection, topic_id: UUID, actor: str = "owner") -> None:
    t = conn.execute("SELECT * FROM topic WHERE id = %s", (topic_id,)).fetchone()
    if t and t["type_key"] and t["parent_id"]:
        from intelligence.services import encyclopedia as enc
        with conn.transaction():
            enc.redirect(conn, topic_id, t["parent_id"], "removed by the owner; its claims went to the page above",
                         actor=actor, section=t["title"])
        return
    n = conn.execute("DELETE FROM topic WHERE id = %s", (topic_id,)).rowcount
    if not n:
        raise GateError("topic not found")
    audit(conn, actor, "topic.deleted", "topic", topic_id)
