"""The skill library: skills found on wiki pages and by search, ranked by favourites and use, written and retired
by themselves.

* A skill belongs to the pages it was written from or chosen for (``skill_topic``) and to every page holding a
  claim its version in use depends on. A page shows its own skills and those of the pages under it.
* Favourites and use are the soft review: a star, runs in the last 90 days and results kept rank a skill up;
  dropped results and challenged claims rank it down. A skill nobody has starred or run for 90 days is dormant:
  it leaves the ranking but stays searchable. Nothing is deleted.
* While the queue is idle, ``schedule_skills`` picks one wiki page with enough claims and no skill yet and has a
  skill written from it (a few a day). Its test decides whether it is used (``skills.auto_decide``).
* A changed claim queues a rewrite of the skills that rely on it (``queue_rewrite``). A rewrite after a withdrawal
  that finds nothing left, or does not pass its test, retires the skill.
"""

from __future__ import annotations

import math
import os
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from intelligence.db import repo
from intelligence.services import GateError
from intelligence.services import skills as skill_svc

NEW_DAYS = 14          # a live skill nobody has run yet is "new" for two weeks
DORMANT_DAYS = 90      # no star and no run for this long: out of the ranking
MIN_CLAIMS = 6         # a page needs this many current claims before a skill is written from it
GROWTH = 5             # a page that gave no skill is looked at again once it has this many more claims
PER_DAY = int(os.environ.get("INTELLIGENCE_AUTO_SKILLS_PER_DAY", "4"))
REWRITE_DEBOUNCE = timedelta(minutes=3)
BUSY = ("queued", "running", "paused", "cancel_requested", "consolidating", "verifying")
LIVE_JOB = ("queued", "running", "paused", "cancel_requested")

_LIBRARY = """
SELECT s.id, s.workspace_id, w.name AS workspace_name, s.slug, s.name, s.origin, s.capabilities, s.created_at,
       s.favorite_at, s.retired_at, s.retired_reason, s.active_version_id,
       av.version AS active_version, av.created_at AS live_since,
       coalesce(av.description, lv.description) AS description,
       coalesce(av.applicability, lv.applicability) AS applicability,
       lv.version AS latest_version, lv.status AS latest_status,
       ex.runs, ex.runs_recent, ex.last_used_at, fb.kept, fb.dropped, ev.cases, ev.passed,
       (SELECT count(DISTINCT f.claim_id) FROM claim_flag f JOIN claim_version cv ON cv.claim_id = f.claim_id
          JOIN skill_dependency d ON d.claim_version_id = cv.id
         WHERE d.skill_version_id = s.active_version_id AND f.status <> 'resolved') AS challenged,
       EXISTS (SELECT 1 FROM research_job j WHERE j.kind IN ('skill_author', 'eval_author', 'evaluation')
               AND j.status IN ('queued','running','paused','cancel_requested')
               AND (j.input->>'skill_id' = s.id::text OR j.input->>'revise_skill_id' = s.id::text)) AS busy
FROM skill s JOIN workspace w ON w.id = s.workspace_id
LEFT JOIN skill_version av ON av.id = s.active_version_id
LEFT JOIN LATERAL (SELECT * FROM skill_version v WHERE v.skill_id = s.id ORDER BY v.version DESC LIMIT 1) lv ON true
LEFT JOIN LATERAL (SELECT count(*) AS runs,
                          count(*) FILTER (WHERE e.created_at > now() - interval '90 days') AS runs_recent,
                          max(e.created_at) AS last_used_at
                   FROM skill_execution e WHERE e.skill_id = s.id) ex ON true
LEFT JOIN LATERAL (SELECT count(*) FILTER (WHERE f.verdict = 'accepted' OR f.rating >= 4) AS kept,
                          count(*) FILTER (WHERE f.verdict = 'rejected' OR f.rating <= 2) AS dropped
                   FROM feedback f JOIN skill_execution e ON e.id = f.execution_id
                   WHERE e.skill_id = s.id AND f.provenance = 'user') fb ON true
LEFT JOIN LATERAL (SELECT jsonb_array_length(coalesce(r.summary->'per_case', '[]')) AS cases,
                          (SELECT count(*) FROM jsonb_array_elements(coalesce(r.summary->'per_case', '[]')) x
                           WHERE x->>'candidate' = 'true') AS passed
                   FROM eval_run r WHERE r.subject_id = s.active_version_id AND r.status = 'completed'
                   ORDER BY r.created_at DESC LIMIT 1) ev ON true
WHERE (%(ws)s::text IS NULL OR s.workspace_id = %(ws)s) AND (%(ids)s::uuid[] IS NULL OR s.id = ANY(%(ids)s::uuid[]))
"""

# Pages per skill: those it was written from or chosen for, and those holding a claim its version in use relies on.
_PAGES = """
SELECT DISTINCT x.skill_id, t.id, t.title, x.written FROM (
    SELECT skill_id, topic_id, reason = 'written' AS written FROM skill_topic WHERE skill_id = ANY(%(ids)s::uuid[])
    UNION
    SELECT s.id, ct.topic_id, false FROM skill s
      JOIN skill_dependency d ON d.skill_version_id = s.active_version_id
      JOIN claim_version cv ON cv.id = d.claim_version_id
      JOIN claim_topic ct ON ct.claim_id = cv.claim_id
     WHERE s.id = ANY(%(ids)s::uuid[])
) x JOIN topic t ON t.id = x.topic_id AND t.kind = 'topic'
ORDER BY x.written DESC, t.title
"""


def _state(r: dict[str, Any]) -> str:
    if r["retired_at"]:
        return "retired"
    if r["active_version_id"]:
        return "live"
    if r["busy"]:
        return "testing"
    return "failed" if r["latest_status"] == "rejected" else "waiting"


def _rank(r: dict[str, Any], now: datetime) -> None:
    """Fill in state, new, dormant and score. The score is the soft review: stars and use, not approval."""
    r["state"] = _state(r)
    r["favorite"] = r["favorite_at"] is not None
    for k in ("runs", "runs_recent", "kept", "dropped", "challenged"):
        r[k] = int(r[k] or 0)
    live = r["state"] == "live"
    since = r["live_since"] or r["created_at"]
    r["new"] = live and r["runs"] == 0 and since > now - timedelta(days=NEW_DAYS)
    r["dormant"] = (live and not r["favorite"] and r["created_at"] < now - timedelta(days=30)
                    and (r["last_used_at"] is None or r["last_used_at"] < now - timedelta(days=DORMANT_DAYS)))
    rate = (r["passed"] / r["cases"]) if r["cases"] else 0.5
    score = (60 if r["favorite"] else 0) + 12 * math.log1p(r["runs_recent"]) + 6 * r["kept"] - 8 * r["dropped"] \
        + (12 if r["new"] else 0) + 10 * rate - 10 * r["challenged"] - (40 if r["dormant"] else 0)
    r["score"] = round(score if live else score - 1000, 2)


def library(conn: psycopg.Connection, ws: str | None = None, q: str | None = None,
            ids: list[str] | None = None) -> list[dict[str, Any]]:
    """Every skill with its state, use and pages, best first. ``q`` keeps the skills whose name, description,
    use, tags, subject or pages contain every word."""
    rows = conn.execute(_LIBRARY, {"ws": ws, "ids": ids}).fetchall()
    pages: dict[str, list[dict]] = {}
    if rows:
        for p in conn.execute(_PAGES, {"ids": [r["id"] for r in rows]}):
            pages.setdefault(str(p["skill_id"]), []).append({"id": p["id"], "title": p["title"],
                                                              "written": p["written"]})
    now = datetime.now(UTC)
    for r in rows:
        r["pages"] = pages.get(str(r["id"]), [])
        _rank(r, now)
    if q and q.strip():
        words = q.lower().split()

        def hay(r: dict[str, Any]) -> str:
            return " ".join([r["name"], r["description"] or "", r["applicability"] or "", r["workspace_name"],
                             " ".join(r["capabilities"] or []), " ".join(p["title"] for p in r["pages"])]).lower()
        rows = [r for r in rows if all(w in hay(r) for w in words)]
        name_hits = {r["id"] for r in rows if all(w in r["name"].lower() for w in words)}
        rows.sort(key=lambda r: (r["state"] in ("retired", "failed"), r["id"] not in name_hits, -r["score"]))
    else:
        rows.sort(key=lambda r: (-r["score"], r["name"].lower()))
    return rows


def skill_pages(conn: psycopg.Connection, skill_id: UUID) -> list[dict[str, Any]]:
    return [{"id": p["id"], "title": p["title"], "written": p["written"]}
            for p in conn.execute(_PAGES, {"ids": [skill_id]})]


# --------------------------------------------------------------------------- pages

def _subtree(conn: psycopg.Connection, topic_id: UUID) -> list[str]:
    return [str(r["id"]) for r in conn.execute(
        """WITH RECURSIVE t AS (SELECT id, 0 AS depth FROM topic WHERE id = %s
                                UNION ALL SELECT c.id, t.depth + 1 FROM topic c JOIN t ON c.parent_id = t.id
                                WHERE t.depth < 3)
           SELECT id FROM t""", (topic_id,))]


def for_topic(conn: psycopg.Connection, topic_id: UUID) -> dict[str, Any]:
    """The skills a reader of this page can run (its own first, then those of the pages under it), and whether one
    is being written from it or why none was."""
    tree = _subtree(conn, topic_id)
    ids = [str(r["skill_id"]) for r in conn.execute(
        """SELECT skill_id FROM skill_topic WHERE topic_id = ANY(%(t)s::uuid[])
           UNION
           SELECT s.id FROM skill s JOIN skill_dependency d ON d.skill_version_id = s.active_version_id
             JOIN claim_version cv ON cv.id = d.claim_version_id
             JOIN claim_topic ct ON ct.claim_id = cv.claim_id WHERE ct.topic_id = ANY(%(t)s::uuid[])""",
        {"t": tree})]
    found = [r for r in library(conn, ids=ids) if r["state"] == "live"] if ids else []
    here = str(topic_id)
    for r in found:
        own = [p for p in r["pages"] if str(p["id"]) == here]
        r["from_page"] = None if own else next((p for p in r["pages"] if str(p["id"]) in tree), None)
    found.sort(key=lambda r: (r["from_page"] is not None, -r["score"]))
    t = conn.execute("SELECT skill_check, workspace_id FROM topic WHERE id = %s", (topic_id,)).fetchone()
    writing = conn.execute(
        """SELECT id, kind, status, created_at FROM research_job WHERE input->>'topic_id' = %s
           AND kind = 'skill_author' AND status IN ('queued','running','paused','cancel_requested')
           ORDER BY created_at DESC LIMIT 1""", (here,)).fetchone()
    if not writing and t and (t["skill_check"] or {}).get("outcome") == "testing":
        sid = t["skill_check"].get("skill_id")
        writing = sid and conn.execute(
            """SELECT id, kind, status, created_at FROM research_job WHERE input->>'skill_id' = %s
               AND kind IN ('eval_author','evaluation') AND status IN ('queued','running','paused','cancel_requested')
               ORDER BY created_at DESC LIMIT 1""", (sid,)).fetchone()
    claims = conn.execute("SELECT count(*) AS n FROM claim_topic WHERE topic_id = %s", (topic_id,)).fetchone()["n"]
    return {"skills": found[:8], "writing": writing or None, "check": t["skill_check"] if t else None,
            "can_write": claims >= 3, "auto": bool(t) and skill_svc.auto_enabled(conn, t["workspace_id"]),
            "enough": claims >= MIN_CLAIMS}


def write_from_topic(conn: psycopg.Connection, topic_id: UUID, *, actor: str = "owner") -> UUID:
    """Have a skill written from a page now (the owner asked: no wait for an idle queue, no daily limit)."""
    t = conn.execute("SELECT id, workspace_id, title FROM topic WHERE id = %s", (topic_id,)).fetchone()
    if t is None:
        raise GateError("topic not found")
    busy = conn.execute("SELECT id FROM research_job WHERE kind = 'skill_author' AND input->>'topic_id' = %s "
                        "AND status IN ('queued','running','paused','cancel_requested') LIMIT 1",
                        (str(topic_id),)).fetchone()
    if busy:
        return busy["id"]
    return _write(conn, t, actor=actor, auto=False)


def _write(conn: psycopg.Connection, t: dict[str, Any], *, actor: str, auto: bool, claims: int | None = None) -> UUID:
    if claims is None:
        claims = conn.execute("SELECT count(*) AS n FROM claim_topic WHERE topic_id = %s", (t["id"],)).fetchone()["n"]
    jid = repo.enqueue_job(conn, t["workspace_id"], f"Write a skill from the wiki page “{t['title']}”",
                           kind="skill_author", title=f"Skill from the page {t['title']}"[:200], actor=actor,
                           input={"topic_id": str(t["id"]), "auto": auto, "independent_cases": True})
    note_topic(conn, t["id"], at=datetime.now(UTC).isoformat(), claims=claims, outcome="writing", job_id=str(jid))
    return jid


def note_topic(conn: psycopg.Connection, topic_id: UUID | str, **fields: Any) -> None:
    fields = {k: v for k, v in fields.items() if v is not None}
    conn.execute("UPDATE topic SET skill_check = coalesce(skill_check, '{}'::jsonb) || %s WHERE id = %s",
                 (Jsonb(fields), topic_id))


def link_topic(conn: psycopg.Connection, skill_id: UUID | str, topic_id: UUID | str, reason: str = "written") -> None:
    conn.execute("INSERT INTO skill_topic (skill_id, topic_id, reason) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",
                 (skill_id, topic_id, reason))


# --------------------------------------------------------------------------- writing by itself

_CANDIDATES = """
WITH cur AS (
    SELECT t.id, t.workspace_id, t.title, t.skill_check, count(*) AS n,
           bool_or(p.learned_at IS NOT NULL) AS learned
    FROM topic t
    JOIN workspace w ON w.id = t.workspace_id
    JOIN claim_topic ct ON ct.topic_id = t.id
    JOIN LATERAL (SELECT cv.status FROM claim_version cv WHERE cv.claim_id = ct.claim_id
                  ORDER BY cv.version DESC LIMIT 1) c ON c.status IN ('provisional', 'reviewed')
    LEFT JOIN topic_progress p ON p.topic_id = t.id
    WHERE t.kind = 'topic' AND (w.config->>'auto_skills') IS DISTINCT FROM 'false'
      AND EXISTS (SELECT 1 FROM topic_article a WHERE a.topic_id = t.id)
      AND NOT EXISTS (SELECT 1 FROM skill_topic st JOIN skill s ON s.id = st.skill_id
                      WHERE st.topic_id = t.id AND s.retired_at IS NULL)
    GROUP BY t.id
)
SELECT cur.* FROM cur
WHERE n >= %(min)s AND (skill_check IS NULL OR n >= coalesce((skill_check->>'claims')::int, 0) + %(growth)s)
  -- a live skill that already relies on half of the page's claims covers it
  AND NOT EXISTS (
      SELECT 1 FROM skill s JOIN skill_dependency d ON d.skill_version_id = s.active_version_id
        JOIN claim_version cv ON cv.id = d.claim_version_id
        JOIN claim_topic ct ON ct.claim_id = cv.claim_id AND ct.topic_id = cur.id
       WHERE s.retired_at IS NULL GROUP BY s.id HAVING count(DISTINCT ct.claim_id) * 2 >= cur.n)
ORDER BY learned DESC, n DESC, title
LIMIT %(limit)s
"""


def candidate_topics(conn: psycopg.Connection, limit: int = 10) -> list[dict[str, Any]]:
    """Pages a skill could be written from, the ones you have learned and the fullest first."""
    return conn.execute(_CANDIDATES, {"min": MIN_CLAIMS, "growth": GROWTH, "limit": limit}).fetchall()


def written_today(conn: psycopg.Connection) -> int:
    return conn.execute(
        """SELECT count(*) AS n FROM research_job WHERE kind = 'skill_author' AND (input->>'auto')::boolean
           AND input ? 'topic_id' AND created_at > now() - interval '1 day'""").fetchone()["n"]


def schedule_skills(conn: psycopg.Connection) -> UUID | None:
    """Write one skill from a wiki page, only while nothing else waits or runs, and a few a day at most."""
    if PER_DAY <= 0:
        return None
    if conn.execute("SELECT 1 FROM research_job WHERE status = ANY(%s) LIMIT 1", (list(BUSY),)).fetchone():
        return None
    if written_today(conn) >= PER_DAY:
        return None
    pick = candidate_topics(conn, limit=1)
    if not pick:
        return None
    t = pick[0]
    return _write(conn, t, actor="scheduler", auto=True, claims=t["n"])


# --------------------------------------------------------------------------- rewriting and retiring by itself

def queue_rewrite(conn: psycopg.Connection, skill_id: UUID, *, reason: str, withdrawn: bool) -> UUID | None:
    """A claim the skill in use relies on changed: rewrite it from the current claims (debounced, one at a time).
    After a withdrawal, a rewrite that finds nothing left or does not pass its test retires the skill."""
    s = conn.execute("SELECT * FROM skill WHERE id = %s", (skill_id,)).fetchone()
    if s is None or s["retired_at"] or not s["active_version_id"]:
        return None
    waiting = conn.execute(
        """SELECT id, input FROM research_job WHERE kind = 'skill_author' AND input->>'revise_skill_id' = %s
           AND status IN ('queued','paused') LIMIT 1""", (str(skill_id),)).fetchone()
    if waiting:
        inp = waiting["input"] or {}
        inp["retire_on_failure"] = bool(inp.get("retire_on_failure")) or withdrawn
        inp["reasons"] = [*(inp.get("reasons") or []), reason][-8:]
        conn.execute("UPDATE research_job SET input = %s WHERE id = %s", (Jsonb(inp), waiting["id"]))
        return waiting["id"]
    jid = repo.enqueue_job(conn, s["workspace_id"], f"Rewrite the skill {s['name']} from the current claims",
                           kind="skill_author", title=f"Rewrite skill: {s['name']}"[:200], actor="system",
                           input={"revise_skill_id": str(skill_id), "auto": True, "independent_cases": False,
                                  "retire_on_failure": withdrawn, "reasons": [reason]})
    conn.execute("UPDATE research_job SET run_after = %s WHERE id = %s", (datetime.now(UTC) + REWRITE_DEBOUNCE, jid))
    repo.audit(conn, "system", "skill.rewrite_queued", "skill", skill_id, reason=reason, job_id=str(jid))
    return jid


def on_claim_changed(conn: psycopg.Connection, claim_id: UUID, reason: str, *, withdrawn: bool) -> list[dict]:
    """Skills in use that rely on this claim: rewritten by themselves, or (automatic skills off) flagged for the
    owner as before."""
    from intelligence.services import inbox
    rows = conn.execute(
        """SELECT DISTINCT s.id AS skill_id, s.name, s.workspace_id, sv.id AS version_id
           FROM skill s JOIN skill_version sv ON sv.id = s.active_version_id
           JOIN skill_dependency d ON d.skill_version_id = sv.id
           JOIN claim_version cv ON cv.id = d.claim_version_id
           WHERE cv.claim_id = %s AND s.retired_at IS NULL""", (claim_id,)).fetchall()
    for r in rows:
        if skill_svc.auto_enabled(conn, r["workspace_id"]):
            r["rewrite_job_id"] = queue_rewrite(conn, r["skill_id"], reason=reason, withdrawn=withdrawn)
        else:
            inbox.add(conn, r["workspace_id"], "impact", "skill", r["skill_id"],
                      f"Impact review: {r['name']} depends on a changed claim", reason=reason,
                      claim_id=claim_id, skill_version_id=r["version_id"])
    return rows
