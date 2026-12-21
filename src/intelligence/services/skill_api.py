"""Skills for the owner's own apps (HTTP API v1): find a skill, read it, check the facts it rests on as they stand
now, run it, and report that an app used it and how that went. Only skills in use are served, always at the version in use: a proposed version is never handed to
an app. The shapes here are a contract, so fields are added, never renamed or removed.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg

from intelligence.jobs.evaluation import skill_system_prompt
from intelligence.services import library
from intelligence.services.skills import export_skill_md

RUNNING = ("queued", "running", "paused", "cancel_requested")


class NotFound(LookupError):
    pass


def _live(conn: psycopg.Connection, ref: str) -> dict[str, Any]:
    """A skill in use, by id or slug. A slug shared by two subjects must be asked for by id."""
    try:
        UUID(ref)
        where, arg = "s.id = %s::uuid", ref
    except ValueError:
        where, arg = "s.slug = %s", ref
    rows = conn.execute(
        f"""SELECT s.id, s.slug, s.name, s.workspace_id, s.retired_at, sv.*, sv.id AS version_id, s.id AS id
            FROM skill s JOIN skill_version sv ON sv.id = s.active_version_id WHERE {where}""", (arg,)).fetchall()
    rows = [r for r in rows if r["retired_at"] is None]
    if len(rows) != 1:
        raise NotFound("no skill in use by that name" if not rows else "two skills share that slug: ask by id")
    return rows[0]


def facts(conn: psycopg.Connection, version_id: UUID, base: str = "") -> list[dict[str, Any]]:
    """The facts a version rests on, read now: each as it stands today, and whether it changed since the version
    was written."""
    out = []
    for r in conn.execute(
            """SELECT cv.claim_id, cv.version, cv.statement AS said, c.workspace_id,
                      cur.version AS now, cur.statement, cur.status, cur.confidence, cur.recorded_at,
                      (SELECT count(*) FROM evidence_link e WHERE e.claim_version_id = cur.id
                         AND e.relation = 'supports') AS sources
               FROM skill_dependency d JOIN claim_version cv ON cv.id = d.claim_version_id
               JOIN claim c ON c.id = cv.claim_id
               JOIN LATERAL (SELECT * FROM claim_version x WHERE x.claim_id = cv.claim_id
                             ORDER BY x.version DESC LIMIT 1) cur ON true
               WHERE d.skill_version_id = %s ORDER BY cur.confidence = 'high' DESC, cur.statement""",
            (version_id,)):
        changed = r["now"] != r["version"]
        out.append({
            "id": str(r["claim_id"]), "statement": r["statement"], "confidence": r["confidence"],
            "status": r["status"], "sources": r["sources"], "as_of": r["recorded_at"].isoformat(),
            "changed_since_written": changed, "said_when_written": r["said"] if changed else None,
            "url": f"{base}/#/{r['workspace_id']}/knowledge/{r['claim_id']}",
        })
    return out


def _warnings(fs: list[dict[str, Any]]) -> list[str]:
    w = []
    changed = sum(f["changed_since_written"] for f in fs)
    gone = sum(f["status"] in ("superseded", "withdrawn") for f in fs)
    if changed:
        w.append(f"{changed} of the facts this skill rests on changed since this version was written")
    if gone:
        w.append(f"{gone} of the facts this skill rests on are no longer held")
    return w


def _links(s: dict[str, Any], base: str) -> dict[str, str]:
    api = f"{base}/api/v1/skills/{s['slug']}"
    return {"self": api, "skill_md": f"{api}/SKILL.md", "facts": f"{api}/facts", "run": f"{api}/run",
            "used": f"{api}/used", "page": f"{base}/#/{s['workspace_id']}/skills/{s['id']}"}


def search(conn: psycopg.Connection, q: str | None = None, limit: int = 50, base: str = "") -> list[dict[str, Any]]:
    """Skills in use, best first (stars and use), or those matching every word of ``q``."""
    rows = [r for r in library.library(conn, None, q) if r["state"] == "live"][:max(1, min(limit, 200))]
    return [{"id": str(r["id"]), "slug": r["slug"], "name": r["name"], "description": r["description"],
             "use_when": r["applicability"], "version": r["active_version"],
             "updated_at": r["live_since"].isoformat() if r["live_since"] else None,
             "favorite": r["favorite_at"] is not None, "runs": r["runs"] or 0,
             "links": _links(r, base)} for r in rows]


def skill(conn: psycopg.Connection, ref: str, base: str = "") -> dict[str, Any]:
    """One skill at the version in use, with its facts as they stand now and the system prompt its test used."""
    s = _live(conn, ref)
    fs = facts(conn, s["version_id"], base)
    proof = conn.execute(
        """SELECT jsonb_array_length(coalesce(summary->'per_case', '[]')) AS cases,
                  (SELECT count(*) FROM jsonb_array_elements(coalesce(summary->'per_case', '[]')) x
                   WHERE x->>'candidate' = 'true') AS passed, finished_at
           FROM eval_run WHERE subject_id = %s AND status = 'completed' ORDER BY created_at DESC LIMIT 1""",
        (s["version_id"],)).fetchone()
    return {
        "id": str(s["id"]), "slug": s["slug"], "name": s["name"], "version": s["version"],
        "content_hash": s["content_hash"], "updated_at": s["created_at"].isoformat(),
        "description": s["description"], "use_when": s["applicability"], "not_when": s["exclusions"],
        "steps": s["instructions"], "input": s["inputs"], "output": s["outputs"], "tools": list(s["permitted_tools"]),
        "system_prompt": skill_system_prompt(s),
        "facts": fs, "warnings": _warnings(fs),
        "tested": {"cases": proof["cases"], "passed": proof["passed"],
                   "at": proof["finished_at"].isoformat() if proof["finished_at"] else None} if proof else None,
        "links": _links(s, base),
    }


def skill_md(conn: psycopg.Connection, ref: str, base: str = "") -> str:
    """The portable SKILL.md of the version in use, with the facts it rests on as they stand now."""
    s = _live(conn, ref)
    md = export_skill_md(conn, s["version_id"]).rstrip()
    fs = facts(conn, s["version_id"], base)
    if fs:
        lines = ["", "", "## Facts it rests on", "",
                 "From the owner's encyclopedia, as they stand now. Prefer them to your own recall."]
        for f in fs:
            note = [x for x in (f["confidence"] and f"{f['confidence']} confidence",
                                f"{f['sources']} source{'s' if f['sources'] != 1 else ''}",
                                f["changed_since_written"] and "changed since this skill was written",
                                f["status"] in ("superseded", "withdrawn") and f["status"]) if x]
            lines.append(f"- {f['statement']} ({', '.join(note)})")
        md += "\n".join(lines)
    return md + "\n"


def run(conn: psycopg.Connection, ref: str, task: str, *, app: str | None = None, use_memory: bool = True) -> dict:
    """Queue a run of the version in use; the app polls ``run_status``."""
    from intelligence.db import repo

    s = _live(conn, ref)
    jid = repo.enqueue_job(conn, s["workspace_id"], task, kind="skill_apply",
                           title=f"Apply {s['name']}" + (f" (for {app})" if app else ""),
                           input={"skill_id": str(s["id"]), "use_memory": use_memory, "use_principles": True,
                                  "caller": app or "api"})
    return run_status(conn, jid)


def run_status(conn: psycopg.Connection, run_id: UUID) -> dict[str, Any]:
    j = conn.execute(
        """SELECT j.id, j.status, j.input, j.output, j.status_reason, j.created_at, j.finished_at, s.slug, s.name
           FROM research_job j LEFT JOIN skill s ON s.id::text = j.input->>'skill_id'
           WHERE j.id = %s AND j.kind = 'skill_apply'""", (run_id,)).fetchone()
    if j is None:
        raise NotFound("no run with that id")
    out = j["output"] or {}
    done = j["status"] not in RUNNING
    return {"id": str(j["id"]), "status": j["status"], "done": done, "skill": j["slug"], "skill_name": j["name"],
            "use_id": out.get("execution_id"),
            "version": out.get("skill_version"), "output": out.get("output"),
            "facts_changed": out.get("stale_claims"), "error": j["status_reason"] if done and j["status"] != "completed" else None,
            "created_at": j["created_at"].isoformat(),
            "finished_at": j["finished_at"].isoformat() if j["finished_at"] else None}


# An app that fetched the skill and called Claude itself says so here, so the use counts like a run on this machine:
# it keeps the skill from fading, ranks it, and shows on its page. How it went is the soft review (kept or dropped).
OUTCOMES = {"kept": "accepted", "changed": "corrected", "dropped": "rejected"}


class BadRequest(ValueError):
    pass


def used(conn: psycopg.Connection, ref: str, *, input: str | None = None, output: str | None = None,
         app: str | None = None, version: int | None = None, model: str | None = None,
         outcome: str | None = None, note: str | None = None) -> dict[str, Any]:
    """Record that an app used the skill. ``version`` is the one the app fetched (default: the one in use)."""
    from intelligence.jobs.apply import dependency_snapshot
    from intelligence.jobs.evaluation import _jsonb

    s = _live(conn, ref)
    v = conn.execute("SELECT id, version, content_hash FROM skill_version WHERE skill_id = %s AND version = %s",
                     (s["id"], version)).fetchone() if version is not None else \
        {"id": s["version_id"], "version": s["version"], "content_hash": s["content_hash"]}
    if v is None:
        raise BadRequest(f"{s['slug']} has no version {version}")
    if outcome is not None and outcome not in OUTCOMES:
        raise BadRequest(f"outcome must be one of {', '.join(OUTCOMES)}")
    snap = dependency_snapshot(conn, v["id"])
    who = app or "an app"
    eid = conn.execute(
        """INSERT INTO skill_execution (workspace_id, skill_id, skill_version_id, input, output, model, content_hash,
               dependency_snapshot, context)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
        (s["workspace_id"], s["id"], v["id"], (input or "").strip() or f"Used by {who}", output, model,
         v["content_hash"], _jsonb(snap), _jsonb({"caller": app or "api", "reported": True})),
    ).fetchone()["id"]
    if outcome:
        _outcome(conn, eid, outcome, note)
    return use(conn, eid)


def report(conn: psycopg.Connection, use_id: UUID, outcome: str, note: str | None = None) -> dict[str, Any]:
    """How a use went, said later: the app often learns it only after the person acted on the answer."""
    if outcome not in OUTCOMES:
        raise BadRequest(f"outcome must be one of {', '.join(OUTCOMES)}")
    if conn.execute("SELECT 1 FROM skill_execution WHERE id = %s", (use_id,)).fetchone() is None:
        raise NotFound("no use with that id")
    _outcome(conn, use_id, outcome, note)
    return use(conn, use_id)


def _outcome(conn: psycopg.Connection, eid: UUID, outcome: str, note: str | None) -> None:
    # The app's latest word counts: an outcome it says again replaces its own earlier one, never the owner's verdict.
    prev = conn.execute("SELECT context->>'outcome_feedback_id' AS f FROM skill_execution WHERE id = %s",
                        (eid,)).fetchone()["f"]
    if prev:
        conn.execute("DELETE FROM feedback WHERE id = %s::uuid", (prev,))
    verdict = OUTCOMES[outcome]
    fid = conn.execute(
        "INSERT INTO feedback (execution_id, verdict, correction, comment) VALUES (%s, %s, %s, %s) RETURNING id",
        (eid, verdict, note if verdict == "corrected" else None, note if verdict != "corrected" else None),
    ).fetchone()["id"]
    conn.execute("UPDATE skill_execution SET context = context || jsonb_build_object('outcome_feedback_id', %s::text) "
                 "WHERE id = %s", (str(fid), eid))


def use(conn: psycopg.Connection, use_id: UUID) -> dict[str, Any]:
    e = conn.execute(
        """SELECT e.id, e.created_at, e.context, e.dependency_snapshot, sv.version, s.slug,
                  (SELECT f.verdict FROM feedback f WHERE f.execution_id = e.id ORDER BY f.created_at DESC LIMIT 1)
                    AS verdict
           FROM skill_execution e JOIN skill s ON s.id = e.skill_id JOIN skill_version sv ON sv.id = e.skill_version_id
           WHERE e.id = %s""", (use_id,)).fetchone()
    if e is None:
        raise NotFound("no use with that id")
    back = {v: k for k, v in OUTCOMES.items()}
    return {"id": str(e["id"]), "skill": e["slug"], "version": e["version"], "app": (e["context"] or {}).get("caller"),
            "outcome": back.get(e["verdict"]), "facts_changed": (e["dependency_snapshot"] or {}).get("stale_claims", 0),
            "recorded_at": e["created_at"].isoformat()}
