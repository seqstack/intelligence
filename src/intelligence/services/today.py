"""The Today page: what's new in what you know, what to learn next, and how the encyclopedia is growing.

The fact of the day is a verified claim with a figure in it (a year, a percentage, a count) on a live page. Once a day
a small job (jobs/today.py) has Claude pick the most memorable from a shortlist; until it has, a rule picks them. A
fact once picked is not offered again until all the others have been, so the same favourites don't come back. The
same day gives the same fact; "another fact" steps through the day's list. The figure doubles as the answer when the
fact is saved for review, so a saved fact asks "… in ____ …?" and expects the figure back.
"""
from __future__ import annotations

import hashlib
import re
from datetime import date, timedelta
from typing import Any
from uuid import UUID

import psycopg

from intelligence.services import lessons

# A figure worth showing large, most telling first: a year or era, a percentage, a big or measured number.
_FIGURES = [
    re.compile(r"\b\d{1,4} (?:BCE|BC|CE|AD)\b"),
    re.compile(r"\b\d+(?:\.\d+)?\s?%"),
    re.compile(r"\b(?:1[0-9]{3}|20[0-9]{2})\b(?![,.]?\d)"),
    re.compile(r"\b\d{1,3}(?:,\d{3})+(?: [a-z]+)?\b"),
    re.compile(r"\b\d{2,}(?:\.\d+)? (?:years|hours|days|atoms|people|species|metres|km|ha|hectares|bottles|grapes)\b"),
]
# Words that usually mark a fact worth telling someone.
_STRIKING = re.compile(r"\b(first|oldest|largest|only|earliest|record|never|most|smallest|longest|fastest|"
                       r"youngest|last|biggest|highest)\b", re.I)
_POOL = 60


def figure(text: str) -> str | None:
    """The figure a fact turns on, as written in it."""
    for rx in _FIGURES:
        m = rx.search(text)
        if m:
            return m.group(0).strip()
    return None


def _area(alias: str) -> str:
    """A LATERAL join giving the encyclopedia area a page sits in (its top page), as area_id and area."""
    return f"""LEFT JOIN LATERAL (WITH RECURSIVE up AS (
                 SELECT u.id, u.parent_id, u.title, 0 AS d FROM topic u WHERE u.id = {alias}.id
                 UNION ALL SELECT p.id, p.parent_id, p.title, up.d + 1 FROM topic p JOIN up ON p.id = up.parent_id
                 WHERE up.d < 8)
               SELECT up.id AS area_id, up.title AS area FROM up ORDER BY up.d DESC LIMIT 1) ar ON true"""


def _candidates(conn: psycopg.Connection) -> list[dict[str, Any]]:
    """Verified, high-confidence claims with a figure, on a live page, with at least one supporting source."""
    rows = conn.execute(
        """SELECT DISTINCT ON (cv.claim_id) cv.claim_id, cv.statement, t.id AS topic_id, t.title AS page,
                  t.workspace_id, ar.area_id, ar.area AS subject,
                  (SELECT count(*) FROM evidence_link e WHERE e.claim_version_id = cv.id
                     AND e.relation = 'supports') AS sources
           FROM claim_version cv
           JOIN claim_topic ct ON ct.claim_id = cv.claim_id
           JOIN topic t ON t.id = ct.topic_id AND t.kind = 'topic' AND t.redirect_to IS NULL AND t.status = 'live'
           """ + _area("t") + """
           WHERE cv.status = 'reviewed' AND cv.confidence = 'high' AND length(cv.statement) BETWEEN 60 AND 400
             AND cv.statement !~ '^\\['
             AND cv.version = (SELECT max(version) FROM claim_version x WHERE x.claim_id = cv.claim_id)
           ORDER BY cv.claim_id, ct.created_at""").fetchall()
    out = []
    for r in rows:
        fig = figure(r["statement"])
        if fig and r["sources"] >= 1:
            out.append({**r, "figure": fig, "score": 2 * len(_STRIKING.findall(r["statement"])) + min(r["sources"], 3)})
    out.sort(key=lambda r: (-r["score"], str(r["claim_id"])))
    return out


def _past_picks(conn: psycopg.Connection, day: date) -> dict[str, str]:
    """Each claim Claude picked on a day before this one, with the last day it was picked."""
    rows = conn.execute(
        """SELECT p->>'claim_id' AS claim_id, max(j.input->>'day') AS last_day FROM research_job j,
                  jsonb_array_elements(CASE WHEN jsonb_typeof(j.output->'picks') = 'array'
                                            THEN j.output->'picks' ELSE '[]'::jsonb END) p
           WHERE j.kind = 'today_facts' AND j.status = 'completed' AND j.input->>'day' < %s
           GROUP BY 1""", (day.isoformat(),)).fetchall()
    return {r["claim_id"]: r["last_day"] for r in rows}


def _unused(conn: psycopg.Connection, day: date, keep: int) -> list[dict[str, Any]]:
    """The candidates not yet picked on an earlier day, so a fact comes back only once all the others have had their
    turn. When fewer than keep are left, the ones picked longest ago come back first to make up the number."""
    cands = _candidates(conn)
    past = _past_picks(conn, day)
    fresh = [r for r in cands if str(r["claim_id"]) not in past]
    if len(fresh) >= keep:
        return fresh
    again = sorted((r for r in cands if str(r["claim_id"]) in past), key=lambda r: past[str(r["claim_id"])])
    return fresh + again[:keep - len(fresh)]


def shortlist(conn: psycopg.Connection, size: int = 80, per_subject: int = 12, day: date | None = None,
              keep: int = 14) -> list[dict[str, Any]]:
    """What Claude picks the day's facts from: the best facts not picked before, a fair share from each area."""
    taken: dict[str, int] = {}
    out = []
    for r in _unused(conn, day or date.today(), keep):
        k = str(r["area_id"])
        if taken.get(k, 0) < per_subject:
            taken[k] = taken.get(k, 0) + 1
            out.append(r)
        if len(out) >= size:
            break
    return out


def _fallback(conn: psycopg.Connection, day: date) -> list[dict[str, Any]]:
    """Until Claude has picked: the best by rule among the facts not picked before, in an order fixed for the pool
    but not by score, so days differ."""
    pool = _unused(conn, day, 14)[:_POOL]
    pool.sort(key=lambda r: hashlib.sha1(str(r["claim_id"]).encode()).hexdigest())
    return pool


def _picked(conn: psycopg.Connection, day: date) -> list[dict[str, Any]] | None:
    """The day's facts as Claude picked them, with each claim's current text."""
    job = conn.execute(
        """SELECT output FROM research_job WHERE kind = 'today_facts' AND status = 'completed'
             AND input->>'day' = %s ORDER BY finished_at DESC LIMIT 1""", (day.isoformat(),)).fetchone()
    picks = ((job or {}).get("output") or {}).get("picks") or []
    out = []
    for p in picks:
        r = conn.execute(
            """SELECT cv.claim_id, cv.statement, t.id AS topic_id, t.title AS page, t.workspace_id, ar.area AS subject,
                      (SELECT count(*) FROM evidence_link e WHERE e.claim_version_id = cv.id
                         AND e.relation = 'supports') AS sources
               FROM claim_version cv JOIN topic t ON t.id = %s """ + _area("t") + """
               WHERE cv.claim_id = %s AND cv.status = 'reviewed' AND t.redirect_to IS NULL
               ORDER BY cv.version DESC LIMIT 1""", (p["topic_id"], p["claim_id"])).fetchone()
        if r and p["figure"] in r["statement"]:
            out.append({**r, "figure": p["figure"]})
    return out or None


def ensure_picks(conn: psycopg.Connection, day: date | None = None) -> None:
    """Queue the day's pick once (one try a day, so a failure doesn't repeat on every visit)."""
    day = day or date.today()
    if conn.execute("SELECT 1 FROM research_job WHERE kind = 'today_facts' AND input->>'day' = %s",
                    (day.isoformat(),)).fetchone():
        return
    if conn.execute("SELECT 1 FROM workspace LIMIT 1").fetchone():
        from intelligence.db import repo
        from intelligence.services import subjects
        repo.enqueue_job(conn, subjects.main(conn)["id"], "Pick the facts of the day for the Today page", kind="today_facts",
                         actor="system", title="Facts of the day", input={"day": day.isoformat()})


def _banner_for(conn: psycopg.Connection, topic_id: Any) -> Any:
    """The page's banner, or the nearest page above it that has one."""
    row = conn.execute(
        """WITH RECURSIVE up AS (SELECT id, parent_id, banner_id, 0 AS d FROM topic WHERE id = %s
             UNION ALL SELECT t.id, t.parent_id, t.banner_id, up.d + 1 FROM topic t JOIN up ON t.id = up.parent_id
             WHERE up.d < 8)
           SELECT banner_id FROM up WHERE banner_id IS NOT NULL ORDER BY d LIMIT 1""", (topic_id,)).fetchone()
    return row["banner_id"] if row else None


# --------------------------------------------------------------------------- the fact's own drawing

def art(conn: psycopg.Connection, claim_id: Any) -> dict[str, Any] | None:
    """The newest drawing made for this fact."""
    return conn.execute("SELECT id, alt, style_key FROM fact_art WHERE claim_id = %s ORDER BY created_at DESC LIMIT 1",
                        (claim_id,)).fetchone()


def recent_art_styles(conn: psycopg.Connection, n: int = 10) -> list[str]:
    return [r["style_key"] for r in conn.execute(
        "SELECT style_key FROM fact_art ORDER BY created_at DESC LIMIT %s", (n,))]


def enqueue_art(conn: psycopg.Connection, ws: str, picks: list[dict[str, Any]], parent: Any = None) -> int:
    """Queue a drawing for each picked fact that has none and none on the way, in the order the facts are shown."""
    from intelligence.db import repo

    n = 0
    for p in picks:
        if art(conn, p["claim_id"]) or conn.execute(
                "SELECT 1 FROM research_job WHERE kind = 'fact_art' AND input->>'claim_id' = %s "
                "AND status IN ('queued', 'running', 'paused')", (str(p["claim_id"]),)).fetchone():
            continue
        jid = repo.enqueue_job(conn, ws, "Draw a picture for a fact of the day", kind="fact_art", actor="system",
                               title="Picture for a fact of the day", parent_job_id=parent,
                               input={"claim_id": str(p["claim_id"]), "topic_id": str(p["topic_id"])})
        # jobs queued together share created_at: a second apart keeps the first fact's picture first
        conn.execute("UPDATE research_job SET run_after = now() + make_interval(secs => %s) WHERE id = %s", (n, jid))
        n += 1
    return n


def store_art(conn: psycopg.Connection, claim_id: Any, *, style_key: str, svg: str | None = None,
              image: bytes | None = None, prompt: str | None = None, brief: str, alt: str, model: str | None,
              job_id: Any) -> Any:
    if (svg is None) == (image is None):
        raise ValueError("a drawing is either an SVG or an image")
    renderer, image_type = ("svg", None) if image is None else ("image", "image/webp")
    return conn.execute(
        """INSERT INTO fact_art (claim_id, style_key, renderer, svg, image, image_type, prompt, brief, alt, model,
                                 job_id)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
        (claim_id, style_key, renderer, svg, image, image_type, prompt, brief, alt, model, job_id)).fetchone()["id"]


def fact(conn: psycopg.Connection, offset: int = 0, day: date | None = None) -> dict[str, Any] | None:
    day = day or date.today()
    picked = _picked(conn, day)
    pool = picked or _fallback(conn, day)
    if not pool:
        return None
    i = (offset if picked else day.toordinal() * 7 + offset) % len(pool)
    f = pool[i]
    a = art(conn, f["claim_id"])
    return {"claim_id": f["claim_id"], "text": f["statement"], "figure": f["figure"], "topic_id": f["topic_id"],
            "page": f["page"], "workspace_id": f["workspace_id"], "subject": f["subject"], "sources": f["sources"],
            "art_id": a["id"] if a else None, "art_alt": a["alt"] if a else "",
            "banner_id": None if a else _banner_for(conn, f["topic_id"]), "n": i + 1, "of": len(pool),
            "picked": bool(picked), "saved": _saved(conn, f["topic_id"], _cloze(f["statement"], f["figure"]))}


def _cloze(text: str, fig: str) -> str:
    return text.replace(fig, "____", 1)


def _saved(conn: psycopg.Connection, topic_id: Any, question: str) -> bool:
    return bool(conn.execute("SELECT 1 FROM recall_item WHERE topic_id = %s AND question = %s AND NOT retired",
                             (topic_id, question)).fetchone())


def save_fact(conn: psycopg.Connection, claim_id: UUID, topic_id: UUID) -> dict[str, Any]:
    """Save a fact for spaced review: its figure blanked out is the question, the figure the answer."""
    row = conn.execute(
        """SELECT statement FROM claim_version WHERE claim_id = %s ORDER BY version DESC LIMIT 1""",
        (claim_id,)).fetchone()
    if not row:
        raise LookupError("claim not found")
    fig = figure(row["statement"])
    if not fig:
        raise ValueError("this fact has no figure to ask about")
    q = _cloze(row["statement"], fig)
    conn.execute(
        """INSERT INTO recall_item (topic_id, question, answer, claim_ids, due_at)
           VALUES (%s, %s, %s, %s::uuid[], now() + %s)
           ON CONFLICT (topic_id, question) DO UPDATE SET retired = false""",
        (topic_id, q, fig, [str(claim_id)], timedelta(days=lessons.FIRST_REVIEW_DAYS)))
    return {"saved": True, "due_in_days": lessons.FIRST_REVIEW_DAYS}


def plan(conn: psycopg.Connection) -> dict[str, Any] | None:
    """The learning plan in hand: the latest one with a stage still to do."""
    p = conn.execute(
        """SELECT p.id, p.title, p.workspace_id FROM project p
           WHERE p.deleted_at IS NULL
             AND EXISTS (SELECT 1 FROM project_stage s WHERE s.project_id = p.id AND s.state <> 'done')
           ORDER BY p.updated_at DESC LIMIT 1""").fetchone()
    if not p:
        return None
    stages = conn.execute("SELECT position, title, state, optional FROM project_stage WHERE project_id = %s "
                          "ORDER BY position", (p["id"],)).fetchall()
    now = next((s for s in stages if s["state"] == "now"), None) or next(s for s in stages if s["state"] != "done")
    return {**p, "stages": stages, "current": now, "done": sum(s["state"] == "done" for s in stages)}


def learned(conn: psycopg.Connection) -> dict[str, Any]:
    rows = conn.execute("""SELECT t.id, t.title, t.workspace_id, p.learned_at FROM topic_progress p
                           JOIN topic t ON t.id = p.topic_id ORDER BY p.learned_at DESC""").fetchall()
    return {"count": len(rows), "recent": rows[:3]}


def fresh(conn: psycopg.Connection, limit: int = 6) -> dict[str, Any]:
    """Pages written for the first time in the last two days, those with a banner first."""
    pages = conn.execute(
        """SELECT t.id, t.title, t.workspace_id, t.banner_id, t.parent_id IS NULL AS top, pt.name AS type_name,
                  a.created_at AS written_at
           FROM topic t JOIN topic_article a ON a.topic_id = t.id AND a.version = 1
           LEFT JOIN page_type pt ON pt.key = t.type_key
           WHERE t.kind = 'topic' AND t.redirect_to IS NULL AND t.status = 'live'
             AND a.created_at > now() - interval '2 days'
           ORDER BY t.banner_id IS NULL, a.created_at DESC LIMIT %s""", (limit,)).fetchall()
    total = conn.execute(
        """SELECT count(*) AS n FROM topic t JOIN topic_article a ON a.topic_id = t.id AND a.version = 1
           WHERE t.kind = 'topic' AND t.redirect_to IS NULL AND a.created_at > now() - interval '2 days'""").fetchone()
    writing = conn.execute("""SELECT count(*) AS n FROM research_job WHERE kind = 'topic_article'
                              AND status IN ('queued', 'running')""").fetchone()
    for p in pages:
        p["kind"] = "New chapter" if p.pop("top") else (p.pop("type_name") or "Page")
        p.pop("type_name", None)
    return {"pages": pages, "total": total["n"], "writing": writing["n"]}


def growth(conn: psycopg.Connection) -> dict[str, Any]:
    """Verified facts per day for the last seven days, and per area of the encyclopedia (a fact counts once, in the
    area of the first page it was placed on)."""
    counts = {r["d"]: r["n"] for r in conn.execute(
        """SELECT recorded_at::date AS d, count(*) AS n FROM claim_version
           WHERE recorded_at::date > current_date - 7 AND status IN ('provisional', 'reviewed') GROUP BY 1""")}
    today = conn.execute("SELECT current_date AS d").fetchone()["d"]
    days = [{"date": today - timedelta(days=k), "n": counts.get(today - timedelta(days=k), 0)} for k in range(6, -1, -1)]
    subjects = conn.execute(
        """SELECT ar.area_id AS id, ar.area AS name, count(*) AS n FROM claim_version cv
           JOIN LATERAL (SELECT t.id FROM claim_topic ct JOIN topic t ON t.id = ct.topic_id
                         WHERE ct.claim_id = cv.claim_id AND t.kind = 'topic' AND t.redirect_to IS NULL
                         ORDER BY ct.created_at LIMIT 1) t ON true
           """ + _area("t") + """
           WHERE cv.recorded_at::date > current_date - 7 AND cv.status IN ('provisional', 'reviewed')
           GROUP BY ar.area_id, ar.area ORDER BY n DESC""").fetchall()
    return {"days": days, "subjects": subjects}


def gaps(conn: psycopg.Connection, limit: int = 3) -> list[dict[str, Any]]:
    """Gaps worth researching next: not researched yet, one per area, the areas that grew most this week first."""
    from intelligence.services.wiki import GAP_RESEARCH
    rows = conn.execute(
        f"""SELECT DISTINCT ON (coalesce(ar.area_id, t.id)) t.id, t.title, t.gap_reason, t.workspace_id,
                   gr.research AS gap_research, ar.area_id, ar.area
            FROM topic t {GAP_RESEARCH} {_area("t")}
            WHERE t.kind = 'gap' AND t.redirect_to IS NULL AND gr.research IS NULL
            ORDER BY coalesce(ar.area_id, t.id), t.created_at DESC""").fetchall()
    busy = {r["id"]: r["n"] for r in growth(conn)["subjects"]}
    rows.sort(key=lambda r: (-busy.get(r.get("area_id"), 0), r["title"]))
    return rows[:limit]


def scheduled(conn: psycopg.Connection) -> dict[str, Any]:
    row = conn.execute("""SELECT count(*) AS n, min(run_after) AS next_at FROM research_job
                          WHERE status = 'queued' AND run_after > now()""").fetchone()
    return {"count": row["n"], "next_at": row["next_at"]}


def view(conn: psycopg.Connection) -> dict[str, Any]:
    ensure_picks(conn)
    return {"fact": fact(conn), "plan": plan(conn), "learned": learned(conn), "fresh": fresh(conn),
            "growth": growth(conn), "gaps": gaps(conn), "scheduled": scheduled(conn)}
