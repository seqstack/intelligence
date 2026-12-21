"""Reflection (design §7.1): ask whether experience justifies a change, and what kind.

Reflection proposes; it never changes a skill. Its output is a reviewable record
with an attribution (skill instructions, knowledge, input, model variance, ...),
alternative explanations, and a test of its own conclusion. The owner then acts:
create a candidate, add regression cases, propose a principle, or record no change.
"""

from __future__ import annotations

import json

from intelligence.jobs.context import B, Interrupted, JobContext, S, SA, enum, obj, structured_profile
from intelligence.jobs.evaluation import _jsonb
from intelligence.jobs.skills import CASE
from intelligence.services import inbox
from intelligence.services import memory as memory_svc

REFLECT_SCHEMA = obj({
    "assessment": S,
    "attribution": enum("skill_instructions", "knowledge_gap", "outdated_knowledge", "input_quality",
                        "out_of_scope_use", "model_variance", "user_preference", "evaluation_gap", "unclear"),
    "generalizable": B,
    "alternatives": SA,
    "uncertainties": SA,
    "recommended_action": enum("no_change", "revise_skill", "add_eval_cases", "research_knowledge",
                               "propose_principle", "narrow_scope"),
    "lead": S,
    "change_summary": S,
    "proposed_instructions": S,
    "proposed_eval_cases": {"type": "array", "items": CASE},
    "proposed_principle": obj({"statement": S, "triggering_conditions": S, "recommended_judgment": S,
                               "exceptions": S, "rationale": S}),
    "test_of_conclusion": S,
})

REFLECT_PROMPT = """You reflect on how a skill has performed and recommend whether anything should change.
Be skeptical: one bad outcome is often input quality, out-of-scope use or model variance, not a skill defect.
"No change" is a good answer when the evidence is thin. Past decisions are listed; do not re-propose a change
that was rejected or judged "no change" unless there is new evidence, and say what is new.

If you recommend revise_skill, write proposed_instructions as the COMPLETE new instructions (not a diff) and
add proposed_eval_cases that would have caught the problem (regression cases; all data inline, synthetic).
If you recommend propose_principle, the principle must be a scoped, testable judgment rule, not generic advice.
lead: what the owner reads above "Replace version {version} with the new one?". Two short sentences in plain words:
what the new version does differently, then why. No field names, ids or step numbers.
Leave fields that do not apply empty. test_of_conclusion: how we would know your conclusion is wrong.

Skill: {name} v{version}
Description: {description}
Instructions:
{instructions}
Use when: {applicability}
Do not use when: {exclusions}

Trigger: {trigger}

Experience memories (most recent first):
{memories}

Recent executions and feedback:
{executions}

Evaluation history:
{evals}

Past change decisions:
{decisions}"""


async def reflection(ctx: JobContext) -> tuple[str, str | None]:
    conn, inp = ctx.conn, ctx.job["input"] or {}
    skill = conn.execute("SELECT * FROM skill WHERE id = %s AND workspace_id = %s",
                         (inp["skill_id"], ctx.ws)).fetchone()
    if skill is None:
        raise Interrupted("failed", "skill not found in this workspace")
    vid = skill["active_version_id"] or conn.execute(
        "SELECT id FROM skill_version WHERE skill_id = %s ORDER BY version DESC LIMIT 1", (skill["id"],)
    ).fetchone()["id"]
    v = conn.execute("SELECT * FROM skill_version WHERE id = %s", (vid,)).fetchone()
    mems = memory_svc.for_skill(conn, skill["id"])
    if inp.get("memory_ids"):
        extra = conn.execute("SELECT * FROM experience_memory WHERE id = ANY(%s::uuid[]) AND workspace_id = %s "
                             "AND deleted_at IS NULL", (inp["memory_ids"], ctx.ws)).fetchall()
        mems = extra + [m for m in mems if m["id"] not in {e["id"] for e in extra}]
    execs = conn.execute(
        """SELECT e.input, e.output, sv.version,
                  (SELECT json_agg(json_build_object('verdict', f.verdict, 'rating', f.rating,
                          'correction', f.correction, 'comment', f.comment)) FROM feedback f
                   WHERE f.execution_id = e.id) AS feedback
           FROM skill_execution e JOIN skill_version sv ON sv.id = e.skill_version_id
           WHERE e.skill_id = %s ORDER BY e.created_at DESC LIMIT 8""", (skill["id"],)).fetchall()
    evals = conn.execute("SELECT summary, created_at, subject_id FROM eval_run WHERE skill_id = %s AND "
                         "status = 'completed' ORDER BY created_at DESC LIMIT 3", (skill["id"],)).fetchall()
    decisions = conn.execute("SELECT decision, summary, rationale, decided_at FROM change_decision "
                             "WHERE object_id = %s ORDER BY decided_at DESC LIMIT 10", (skill["id"],)).fetchall()
    prompt = REFLECT_PROMPT.format(
        name=skill["name"], version=v["version"], description=v["description"], instructions=v["instructions"],
        applicability=v["applicability"], exclusions=v["exclusions"],
        trigger=inp.get("trigger") or ctx.job["prompt"],
        memories="\n".join(f"- [{m['provenance']}] {m['title']}: {m['feedback'] or m['observation'][:300]}"
                           for m in mems[:15]) or "(none)",
        executions="\n".join(f"- v{e['version']} input: {e['input'][:300]!r}\n  output: {(e['output'] or '')[:500]!r}"
                             f"\n  feedback: {json.dumps(e['feedback'])}" for e in execs) or "(none)",
        evals="\n".join(f"- {e['created_at']:%Y-%m-%d}: " + json.dumps(
            {k: (e["summary"] or {}).get(k) for k in ("variants", "regressions", "critical_failures")})
            for e in evals) or "(none)",
        decisions="\n".join(f"- {d['decided_at']:%Y-%m-%d} {d['decision']}: {d['summary']} — {d['rationale'][:200]}"
                            for d in decisions) or "(none)")
    o = await ctx.session(prompt, structured_profile("reflection", REFLECT_SCHEMA, max_turns=3, budget=1.5,
                                                     effort="high"))
    ctx.ensure(o)
    r = o.result.structured_output or {}
    rid = conn.execute(
        """INSERT INTO reflection (workspace_id, job_id, skill_id, trigger, memory_ids, assessment, attribution,
               generalizable, detail, recommended_action, proposal)
           VALUES (%s,%s,%s,%s,%s::uuid[],%s,%s,%s,%s,%s,%s) RETURNING id""",
        (ctx.ws, ctx.id, skill["id"], inp.get("trigger") or "manual", [str(m["id"]) for m in mems[:15]],
         r.get("assessment", ""), r.get("attribution", "unclear"), r.get("generalizable"),
         _jsonb({k: r.get(k) for k in ("alternatives", "uncertainties", "test_of_conclusion", "change_summary", "lead")}),
         r.get("recommended_action", "no_change"),
         _jsonb({"instructions": r.get("proposed_instructions") or "",
                 "eval_cases": r.get("proposed_eval_cases") or [],
                 "principle": r.get("proposed_principle") if (r.get("proposed_principle") or {}).get("statement")
                 else None, "base_version_id": str(v["id"])})),
    ).fetchone()["id"]
    inbox.resolve(conn, "reflection_suggested", skill["id"])
    inbox.add(conn, ctx.ws, "reflection", "reflection", rid,
              f"Reflection on {skill['name']}: {r.get('recommended_action', 'no_change')}",
              skill_id=skill["id"], attribution=r.get("attribution"))
    ctx.update(output={"reflection_id": str(rid), "recommended_action": r.get("recommended_action")})
    return "completed", None
