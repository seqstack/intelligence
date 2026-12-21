"""Wisdom (design §7): an experiment, not a second system prompt.

A principle is a scoped, testable judgment rule. It is only retrieved when
approved, and only its statement, conditions, judgment and exceptions are
shared with agents (never its evidence), so cross-workspace principles cannot
leak personal or restricted evidence. Approval shows the result of the
skill-only vs skill+principle experiment.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from intelligence.db.repo import audit
from intelligence.services import GateError, inbox
from intelligence.services.knowledge import _review
from intelligence.services.skills import slugify

TEXT_FIELDS = ("statement", "triggering_conditions", "recommended_judgment", "exceptions", "rationale")


def propose(conn: psycopg.Connection, *, workspace_id: str | None, spec: dict[str, Any],
            principle_id: UUID | None = None, reflection_id: UUID | None = None, evidence: dict | None = None,
            actor: str = "owner") -> dict[str, Any]:
    if not spec.get("statement", "").strip():
        raise GateError("a principle needs a statement")
    with conn.transaction():
        if principle_id is None:
            slug = base = slugify(spec.get("slug") or spec["statement"][:50])
            n = 2
            while conn.execute("SELECT 1 FROM principle WHERE slug = %s", (slug,)).fetchone():
                slug, n = f"{base}-{n}", n + 1
            principle_id = conn.execute("INSERT INTO principle (workspace_id, slug) VALUES (%s,%s) RETURNING id",
                                        (workspace_id, slug)).fetchone()["id"]
        version = conn.execute("SELECT coalesce(max(version),0)+1 v FROM principle_version WHERE principle_id=%s",
                               (principle_id,)).fetchone()["v"]
        pv = conn.execute(
            """INSERT INTO principle_version (principle_id, version, statement, triggering_conditions,
                   recommended_judgment, exceptions, rationale, evidence, created_from_reflection)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
            (principle_id, version, *(spec.get(k, "") for k in TEXT_FIELDS), Jsonb(evidence or {}), reflection_id),
        ).fetchone()["id"]
        audit(conn, actor, "principle.proposed", "principle_version", pv)
    inbox.add(conn, workspace_id, "principle_candidate", "principle_version", pv,
              f"Principle candidate: {spec['statement'][:100]}")
    return {"principle_id": principle_id, "version_id": pv, "version": version}


def experiment_result(conn: psycopg.Connection, version_id: UUID) -> dict[str, Any] | None:
    run = conn.execute(
        """SELECT * FROM eval_run WHERE subject_type = 'principle_version' AND subject_id = %s
           AND status = 'completed' ORDER BY created_at DESC LIMIT 1""", (version_id,)).fetchone()
    if run is None:
        return None
    v = (run["summary"] or {}).get("variants", {})
    base, cand = v.get("baseline", {}), v.get("candidate", {})
    return {"eval_run_id": run["id"], "baseline": base, "with_principle": cand,
            "improved": cand.get("mean_score", 0) > base.get("mean_score", 0),
            "regressions": (run["summary"] or {}).get("regressions", [])}


def review(conn: psycopg.Connection, version_id: UUID, *, decision: str, rationale: str, scope_note: str = "",
           reviewer: str = "owner") -> dict[str, Any]:
    status = {"approve": "approved", "limit": "limited", "retire": "retired", "reject": "rejected"}.get(decision)
    if status is None:
        raise GateError("decision must be approve, limit, retire or reject")
    if not rationale.strip():
        raise GateError("a decision needs a rationale")
    pv = conn.execute("""SELECT pv.*, p.workspace_id FROM principle_version pv JOIN principle p
                         ON p.id = pv.principle_id WHERE pv.id = %s""", (version_id,)).fetchone()
    if pv is None:
        raise GateError("principle version not found")
    exp = experiment_result(conn, version_id)
    warnings = []
    if status in ("approved", "limited"):
        if exp is None:
            warnings.append("approved without a completed experiment")
        elif not exp["improved"]:
            warnings.append("experiment showed no improvement over skill-only")
    with conn.transaction():
        if status in ("approved", "limited"):
            # one live version per principle
            conn.execute("""UPDATE principle_version SET status = 'retired' WHERE principle_id = %s AND id <> %s
                            AND status IN ('approved','limited')""", (pv["principle_id"], version_id))
        conn.execute("UPDATE principle_version SET status = %s, scope_note = %s WHERE id = %s",
                     (status, scope_note or pv["scope_note"], version_id))
        conn.execute(
            """INSERT INTO change_decision (workspace_id, object_type, object_id, to_version_id, decision, summary,
                   rationale, evidence, scope, decided_by)
               VALUES (%s,'principle',%s,%s,%s,%s,%s,%s,%s,%s)""",
            (pv["workspace_id"], pv["principle_id"], version_id,
             {"approved": "adopted", "limited": "adopted", "retired": "withdrawn", "rejected": "rejected"}[status],
             f"Principle {status}: {pv['statement'][:150]}", rationale,
             Jsonb({"experiment": exp, "warnings": warnings}), scope_note, reviewer),
        )
        if pv["workspace_id"]:  # review rows are workspace-scoped; global principles rely on the decision record
            _review(conn, pv["workspace_id"], "principle_version", version_id,
                    "approve" if status in ("approved", "limited") else "reject", rationale, reviewer)
        audit(conn, reviewer, f"principle.{status}", "principle_version", version_id)
    inbox.resolve(conn, "principle_candidate", version_id)
    return {"status": status, "warnings": warnings}


def approved_for(conn: psycopg.Connection, workspace_id: str) -> list[dict[str, Any]]:
    """Approved principles visible in a workspace: its own plus cross-workspace ones. No evidence."""
    return conn.execute(
        """SELECT pv.id, p.slug, pv.statement, pv.triggering_conditions, pv.recommended_judgment, pv.exceptions,
                  pv.status, pv.scope_note
           FROM principle_version pv JOIN principle p ON p.id = pv.principle_id
           WHERE pv.status IN ('approved', 'limited') AND (p.workspace_id = %s OR p.workspace_id IS NULL)""",
        (workspace_id,),
    ).fetchall()


def list_principles(conn: psycopg.Connection, workspace_id: str | None) -> list[dict[str, Any]]:
    rows = conn.execute(
        """SELECT DISTINCT ON (p.id) p.id, p.slug, p.workspace_id, pv.id AS version_id, pv.version, pv.statement,
                  pv.triggering_conditions, pv.recommended_judgment, pv.exceptions, pv.rationale, pv.status,
                  pv.scope_note, pv.created_at, pv.evidence
           FROM principle p JOIN principle_version pv ON pv.principle_id = p.id
           WHERE %(ws)s::text IS NULL OR p.workspace_id = %(ws)s OR p.workspace_id IS NULL
           ORDER BY p.id, pv.version DESC""", {"ws": workspace_id}).fetchall()
    for r in rows:
        r["experiment"] = experiment_result(conn, r["version_id"])
        if workspace_id and r["workspace_id"] not in (None, workspace_id):
            r["evidence"] = {}
    return rows
