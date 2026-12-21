"""Skill execution (design §5.4, §6): run an approved skill on a real task.

Only the active (approved) version runs outside evaluation. The execution
record pins the version, content hash, model, CLI version and a snapshot of
the claims the version depends on (flagging any that changed since), plus the
memories and principles supplied, so feedback can be attributed later.
"""

from __future__ import annotations

from typing import Any

from intelligence.jobs.context import Interrupted, JobContext, text_profile
from intelligence.jobs.evaluation import _jsonb, skill_system_prompt
from intelligence.services import memory as memory_svc
from intelligence.services.principles import approved_for


def dependency_snapshot(conn, version_id) -> dict[str, Any]:
    rows = conn.execute(
        """SELECT cv.id, cv.claim_id, cv.version, cv.status, cv.statement,
                  (SELECT max(version) FROM claim_version x WHERE x.claim_id = cv.claim_id) AS latest,
                  d.principle_version_id
           FROM skill_dependency d LEFT JOIN claim_version cv ON cv.id = d.claim_version_id
           WHERE d.skill_version_id = %s""", (version_id,)).fetchall()
    claims = [{"claim_version_id": str(r["id"]), "claim_id": str(r["claim_id"]), "version": r["version"],
               "latest_version": r["latest"], "stale": r["latest"] != r["version"]} for r in rows if r["id"]]
    return {"claims": claims, "principles": [str(r["principle_version_id"]) for r in rows
                                             if r["principle_version_id"]],
            "stale_claims": sum(c["stale"] for c in claims)}


async def skill_apply(ctx: JobContext) -> tuple[str, str | None]:
    conn, inp = ctx.conn, ctx.job["input"] or {}
    skill = conn.execute("SELECT * FROM skill WHERE id = %s AND workspace_id = %s",
                         (inp["skill_id"], ctx.ws)).fetchone()
    if skill is None or skill["active_version_id"] is None:
        raise Interrupted("failed", "skill has no approved version; candidates only run in evaluation")
    v = conn.execute("SELECT sv.*, s.name FROM skill_version sv JOIN skill s ON s.id = sv.skill_id "
                     "WHERE sv.id = %s", (skill["active_version_id"],)).fetchone()
    task = ctx.job["prompt"]
    memories = memory_svc.recall(conn, ctx.ws, task[:300], limit=4, include_synthetic=False) \
        if inp.get("use_memory", True) else []
    principles = approved_for(conn, ctx.ws) if inp.get("use_principles", True) else []
    p = text_profile(f"skill:{skill['slug']}", tools=list(v["permitted_tools"]),
                     max_turns=12 if v["permitted_tools"] else 3, budget=1.5)
    p.system_prompt = skill_system_prompt(v, principles=principles, memories=memories)
    snap = dependency_snapshot(conn, v["id"])
    o = await ctx.session(task, p)
    ctx.ensure(o)
    output = o.final_text or (o.result.result or "")
    job = conn.execute("SELECT model, cli_version FROM research_job WHERE id = %s", (ctx.id,)).fetchone()
    eid = conn.execute(
        """INSERT INTO skill_execution (workspace_id, skill_id, skill_version_id, job_id, input, output, model,
               cli_version, content_hash, dependency_snapshot, context)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
        (ctx.ws, skill["id"], v["id"], ctx.id, task, output, job["model"], job["cli_version"], v["content_hash"],
         _jsonb(snap), _jsonb({"memories": [str(m["id"]) for m in memories],
                               "principles": [str(x["id"]) for x in principles],
                               **({"caller": inp["caller"]} if inp.get("caller") else {})})),
    ).fetchone()["id"]
    ctx.update(output={"execution_id": str(eid), "skill_version": v["version"], "output": output,
                       "stale_claims": snap["stale_claims"]})
    return "completed", (f"{snap['stale_claims']} dependency claim(s) changed since approval"
                         if snap["stale_claims"] else None)
