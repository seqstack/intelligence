"""Acting on a reflection (design §7.1). Every path leaves a change decision or an explicit dismissal."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg

from intelligence.db.repo import audit
from intelligence.services import GateError, inbox
from intelligence.services import principles as principle_svc
from intelligence.services import skills as skill_svc

ACTIONS = ("create_candidate", "add_eval_cases", "propose_principle", "no_change", "dismiss")


def get(conn: psycopg.Connection, reflection_id: UUID) -> dict[str, Any]:
    r = conn.execute("SELECT r.*, s.name AS skill_name FROM reflection r LEFT JOIN skill s ON s.id = r.skill_id "
                     "WHERE r.id = %s", (reflection_id,)).fetchone()
    if r is None:
        raise GateError("reflection not found")
    return r


def list_reflections(conn: psycopg.Connection, workspace_id: str) -> list[dict[str, Any]]:
    return conn.execute("SELECT r.*, s.name AS skill_name FROM reflection r LEFT JOIN skill s ON s.id = r.skill_id "
                        "WHERE r.workspace_id = %s ORDER BY r.created_at DESC LIMIT 100", (workspace_id,)).fetchall()


def act(conn: psycopg.Connection, reflection_id: UUID, action: str, *, rationale: str, reviewer: str = "owner",
        instructions: str | None = None, principle_scope: str = "workspace") -> dict[str, Any]:
    if action not in ACTIONS:
        raise GateError(f"action must be one of {ACTIONS}")
    if not rationale.strip():
        raise GateError("acting on a reflection needs a rationale")
    r = get(conn, reflection_id)
    if r["status"] != "open":
        raise GateError(f"reflection already {r['status']}")
    prop = r["proposal"] or {}
    evidence = {"reflections": [str(reflection_id)], "memories": [str(m) for m in r["memory_ids"]]}
    result: dict[str, Any] = {"action": action}
    if action == "create_candidate":
        skill = conn.execute("SELECT * FROM skill WHERE id = %s", (r["skill_id"],)).fetchone()
        base = conn.execute("SELECT * FROM skill_version WHERE id = %s",
                            (skill["active_version_id"] or prop.get("base_version_id"),)).fetchone()
        new_instr = (instructions or prop.get("instructions") or "").strip()
        if not new_instr:
            raise GateError("the reflection has no proposed instructions; provide instructions")
        deps = [d["claim_version_id"] for d in conn.execute(
            "SELECT claim_version_id FROM skill_dependency WHERE skill_version_id = %s AND claim_version_id "
            "IS NOT NULL", (base["id"],))]
        spec = {k: base[k] for k in skill_svc.CONTENT_FIELDS}
        spec.update(name=skill["name"], instructions=new_instr,
                    rationale=f"From reflection: {r['assessment'][:300]}")
        result.update(skill_svc.create_candidate(
            conn, r["workspace_id"], spec, skill_id=skill["id"], parent_version_id=base["id"],
            claim_version_ids=[str(d) for d in deps], motivated_by=evidence, cases=prop.get("eval_cases"),
            case_source="reflection", actor=reviewer))
        if skill_svc.auto_enabled(conn, r["workspace_id"]):  # its test decides whether it replaces the one in use
            result["test_job_id"] = skill_svc.queue_test(conn, result["version_id"], actor=reviewer)
    elif action == "add_eval_cases":
        cap = (conn.execute("SELECT capabilities FROM skill WHERE id = %s", (r["skill_id"],)).fetchone()
               ["capabilities"] or [None])[0]
        result["cases"] = [skill_svc.add_case(conn, r["workspace_id"], r["skill_id"], {**c, "capability": cap},
                                              source="reflection", source_ref=str(reflection_id))
                           for c in prop.get("eval_cases") or []]
    elif action == "propose_principle":
        if not prop.get("principle"):
            raise GateError("the reflection proposed no principle")
        result.update(principle_svc.propose(
            conn, workspace_id=None if principle_scope == "global" else r["workspace_id"],
            spec=prop["principle"], reflection_id=reflection_id, evidence=evidence, actor=reviewer))
    elif action == "no_change":
        result["decision_id"] = skill_svc.record_no_change(
            conn, r["skill_id"], summary=f"No change after reflection ({r['attribution']})",
            rationale=rationale, evidence=evidence, reviewer=reviewer)
    status = "dismissed" if action == "dismiss" else "acted"
    conn.execute("UPDATE reflection SET status = %s WHERE id = %s", (status, reflection_id))
    audit(conn, reviewer, f"reflection.{action}", "reflection", reflection_id, rationale=rationale)
    inbox.resolve(conn, "reflection", reflection_id)
    return _plain(result)


def _plain(d: dict[str, Any]) -> dict[str, Any]:
    return {k: (str(v) if isinstance(v, UUID) else [str(x) for x in v] if isinstance(v, list) else v)
            for k, v in d.items()}
