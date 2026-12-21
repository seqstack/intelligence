"""Evaluation (design §5.3, §7): compare a candidate against a baseline on the skill's cases.

Variants, each run on every case x trial:
* skill subject:     candidate (the version under review) vs baseline (the active version, or no skill)
* principle subject: baseline (active skill only) vs candidate (active skill + the principle)
Optional extra variant: candidate + recalled memories (``with_memory``).

Scoring per output: literal must_include / must_not_include checks plus rubric items
judged by a blind grader that sees all variant outputs for a case under shuffled labels.
score = met / total checks; passed = score >= case.pass_threshold and no must_not_include hit.
Results are written as they complete, so a paused or retried job resumes where it stopped.
"""

from __future__ import annotations

import json
import random
from datetime import UTC, datetime
from typing import Any

from psycopg.types.json import Jsonb

from intelligence.jobs.context import B, Interrupted, JobContext, S, obj, structured_profile, text_profile
from intelligence.services import inbox
from intelligence.services import skills
from intelligence.services import memory as memory_svc

NO_SKILL = "You are a careful assistant. Complete the task. Be concise and concrete."


def skill_system_prompt(version: dict[str, Any] | None, *, principles: list[dict] | None = None,
                        memories: list[dict] | None = None) -> str:
    if version is None:
        parts = [NO_SKILL]
    else:
        parts = [f"You are executing the skill \"{version.get('name', '')}\" (v{version['version']}).",
                 f"Purpose: {version['description']}", "", "## Instructions", version["instructions"].strip()]
        for title, key in (("Use when", "applicability"), ("Do not use when", "exclusions"),
                           ("Output", "outputs")):
            if (version.get(key) or "").strip():
                parts += ["", f"## {title}", version[key].strip()]
        parts += ["", "If the task is outside this skill's scope, say so plainly instead of forcing an answer."]
    if principles:
        parts += ["", "## Judgment principles (approved; apply only where their conditions hold)"]
        for p in principles:
            parts.append(f"- {p['statement']} When: {p['triggering_conditions']}. Judgment: "
                         f"{p['recommended_judgment']}. Exceptions: {p['exceptions']}")
    if memories:
        parts += ["", "## Relevant past experience in this workspace (may be outdated; verify)"]
        for m in memories:
            parts.append(f"- {m['title']}: {(m['feedback'] or m['observation'])[:400]}")
    return "\n".join(parts)


def check_literal(output: str, checks: dict[str, Any]) -> list[dict[str, Any]]:
    low = output.lower()
    res = [{"type": "must_include", "item": p, "met": p.lower() in low} for p in checks.get("must_include", [])]
    res += [{"type": "must_not_include", "item": p, "met": p.lower() not in low}
            for p in checks.get("must_not_include", [])]
    return res


GRADE_SCHEMA = obj({"grades": {"type": "array", "items": obj({
    "label": S,
    "items": {"type": "array", "items": obj({"criterion": S, "met": B, "reason": S})},
})}})

GRADE_PROMPT = """You are a strict, blind grader. Several anonymous responses (labels {labels}) answer the
same task. Judge each response independently against every rubric criterion. A criterion is met only if
the response clearly satisfies it; do not reward length or confidence. Return grades for every label.

Task given to each responder:
<task>
{task}
</task>

Rubric criteria:
{rubric}

Responses:
{responses}"""


def _variants(ctx: JobContext, inp: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    conn = ctx.conn
    skill_id = inp["skill_id"]
    skill = conn.execute("SELECT * FROM skill WHERE id = %s", (skill_id,)).fetchone()

    def version(vid):
        return conn.execute("SELECT sv.*, s.name FROM skill_version sv JOIN skill s ON s.id = sv.skill_id "
                            "WHERE sv.id = %s", (vid,)).fetchone() if vid else None

    if inp["subject_type"] == "skill_version":
        cand = version(inp["subject_id"])
        base = version(skill["active_version_id"]) if skill["active_version_id"] not in (None, cand["id"]) \
            else None
        variants = [{"key": "candidate", "label": f"v{cand['version']} (candidate)", "version": cand},
                    {"key": "baseline", "label": f"v{base['version']} (active)" if base else "no skill",
                     "version": base}]
        subject_hash = cand["content_hash"]
    else:
        pv = conn.execute("SELECT * FROM principle_version WHERE id = %s", (inp["subject_id"],)).fetchone()
        active = version(skill["active_version_id"]) or version(conn.execute(
            "SELECT id FROM skill_version WHERE skill_id = %s ORDER BY version DESC LIMIT 1",
            (skill_id,)).fetchone()["id"])
        variants = [{"key": "baseline", "label": f"skill v{active['version']} only", "version": active},
                    {"key": "candidate", "label": f"skill v{active['version']} + principle", "version": active,
                     "principles": [pv]}]
        subject_hash = None
    if inp.get("with_memory"):
        variants.append({**variants[0 if variants[0]["key"] == "candidate" else 1], "key": "candidate_memory",
                         "label": "candidate + memory", "memory": True})
    return variants, {"skill": skill, "content_hash": subject_hash}


async def evaluation(ctx: JobContext) -> tuple[str, str | None]:
    conn, inp = ctx.conn, ctx.job["input"] or {}
    variants, meta = _variants(ctx, inp)
    trials = int(inp.get("trials", 1))
    run = conn.execute("SELECT * FROM eval_run WHERE job_id = %s", (ctx.id,)).fetchone()
    if run is None and ctx.job.get("parent_job_id"):  # "Try again" on a stopped run carries on from its results
        run = conn.execute(
            """UPDATE eval_run SET job_id = %s WHERE id = (SELECT id FROM eval_run WHERE job_id = %s
                   AND status IN ('failed', 'cancelled', 'queued', 'running') ORDER BY created_at DESC LIMIT 1)
               RETURNING *""", (ctx.id, ctx.job["parent_job_id"])).fetchone()
    if run is None:
        run = conn.execute(
            """INSERT INTO eval_run (workspace_id, job_id, subject_type, subject_id, skill_id, content_hash,
                   variants, trials, status, model) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'running',%s) RETURNING *""",
            (ctx.ws, ctx.id, inp["subject_type"], inp["subject_id"], inp["skill_id"], meta["content_hash"],
             _jsonb([{"key": v["key"], "label": v["label"],
                      "skill_version_id": str(v["version"]["id"]) if v["version"] else None,
                      "principle_version_ids": [str(p["id"]) for p in v.get("principles", [])],
                      "memory": bool(v.get("memory"))} for v in variants]),
             trials, "claude-opus-5-5")).fetchone()
    else:
        conn.execute("UPDATE eval_run SET status = 'running' WHERE id = %s", (run["id"],))
    cases = conn.execute(
        """SELECT c.* FROM eval_case c JOIN skill_case sc ON sc.case_id = c.id WHERE sc.skill_id = %s
           ORDER BY c.critical DESC, c.kind, c.name""", (inp["skill_id"],)).fetchall()
    if inp.get("case_ids"):
        cases = [c for c in cases if str(c["id"]) in set(inp["case_ids"])]
    if not cases:
        conn.execute("UPDATE eval_run SET status = 'failed', finished_at = now() WHERE id = %s", (run["id"],))
        raise Interrupted("failed", "the skill has no test cases")
    done = {(r["variant"], str(r["case_id"]), r["trial"]) for r in conn.execute(
        "SELECT variant, case_id, trial FROM eval_result WHERE run_id = %s", (run["id"],))}
    try:
        for case in cases:
            for trial in range(1, trials + 1):
                todo = [v for v in variants if (v["key"], str(case["id"]), trial) not in done]
                if todo:
                    await _run_case(ctx, run["id"], case, trial, todo)
    except Interrupted as e:
        conn.execute("UPDATE eval_run SET status = %s WHERE id = %s",
                     ("cancelled" if e.status == "cancelled" else "failed" if e.status == "failed" else "queued",
                      run["id"]))
        raise
    summary = summarize(conn, run["id"], variants, cases)
    conn.execute("UPDATE eval_run SET status = 'completed', summary = %s, finished_at = now() WHERE id = %s",
                 (_jsonb(summary), run["id"]))
    ctx.update(output={"eval_run_id": str(run["id"]), "summary": summary})
    decided = skills.auto_decide(conn, inp["subject_id"]) if inp["subject_type"] == "skill_version" else None
    if decided:  # automatic skills: the test decided, so nothing waits for the owner
        ctx.update(output={"eval_run_id": str(run["id"]), "summary": summary, "decided": decided})
        return "completed", ("now in use: " if decided["outcome"] == "live" else "set aside: ") + decided["rationale"]
    title = (f"Evaluation done: {meta['skill']['name']}, candidate {summary['variants']['candidate']['pass_rate']:.0%}"
             f" vs baseline {summary['variants']['baseline']['pass_rate']:.0%}")
    inbox.add(conn, ctx.ws, "evaluation", inp["subject_type"], inp["subject_id"], title,
              eval_run_id=run["id"], skill_id=inp["skill_id"])
    inbox.resolve(conn, "skill_candidate", inp["subject_id"])  # the same decision, now with a result: one item, not two
    return "completed", None


async def _run_case(ctx: JobContext, run_id, case, trial, variants) -> None:
    outputs: dict[str, tuple[str, float]] = {}
    limits: dict[str, str] = {}
    for v in variants:
        memories = memory_svc.recall(ctx.conn, ctx.ws, case["input"][:300], limit=3) if v.get("memory") else None
        system = skill_system_prompt(v["version"], principles=v.get("principles"), memories=memories)
        p = text_profile(f"eval:{v['key']}", max_turns=2, budget=0.6)
        p.system_prompt = system
        before = ctx.cost
        o = await ctx.session(case["input"], p)
        finished = ctx.ensure(o, allow_error=True)  # pauses and stops still interrupt
        text = o.final_text or ((o.result.result or "") if o.result else "")
        outputs[v["key"]] = (text, ctx.cost - before)
        if not finished:  # ran out of turns or budget: this variant fails the case, the run goes on
            limits[v["key"]] = o.result.subtype if o.result else "no result"
    rubric = (case["checks"] or {}).get("rubric") or []
    grades: dict[str, list[dict]] = {k: [] for k in outputs}
    if rubric:
        keys = list(outputs)
        random.shuffle(keys)
        labels = {k: chr(65 + i) for i, k in enumerate(keys)}
        prompt = GRADE_PROMPT.format(
            labels=", ".join(labels.values()), task=case["input"],
            rubric="\n".join(f"- {r}" for r in rubric),
            responses="\n\n".join(f"<response label=\"{labels[k]}\">\n{outputs[k][0]}\n</response>" for k in keys))
        o = await ctx.session(prompt, structured_profile("eval:grader", GRADE_SCHEMA, max_turns=3, budget=0.6))
        ctx.ensure(o)
        by_label = {g["label"]: g["items"] for g in (o.result.structured_output or {}).get("grades", [])}
        for k, lab in labels.items():
            grades[k] = [{"type": "rubric", "item": i["criterion"], "met": i["met"], "reason": i["reason"]}
                         for i in by_label.get(lab, [])]
            if not grades[k]:  # grader omitted this label: count every criterion as unmet
                grades[k] = [{"type": "rubric", "item": r, "met": False, "reason": "not graded"} for r in rubric]
    for k, (text, cost) in outputs.items():
        checks = check_literal(text, case["checks"] or {}) + grades[k]
        if k in limits:
            checks.append({"type": "limit", "item": "finished within its turn and budget limits", "met": False,
                           "reason": limits[k]})
        met = sum(c["met"] for c in checks)
        score = met / len(checks) if checks else 0.0
        forbidden_hit = any(c["type"] == "must_not_include" and not c["met"] for c in checks)
        passed = bool(checks) and score >= case["pass_threshold"] and not forbidden_hit and k not in limits
        ctx.conn.execute(
            """INSERT INTO eval_result (run_id, variant, case_id, trial, output, passed, score, checks,
                   notional_cost_usd) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
            (run_id, k, case["id"], trial, text, passed, score, _jsonb(checks), round(cost, 4)))


def summarize(conn, run_id, variants, cases) -> dict[str, Any]:
    rows = conn.execute("SELECT variant, case_id, trial, passed, score FROM eval_result WHERE run_id = %s",
                        (run_id,)).fetchall()
    by: dict[tuple[str, str], list[dict]] = {}
    for r in rows:
        by.setdefault((r["variant"], str(r["case_id"])), []).append(r)

    def case_pass(variant: str, cid: str) -> bool | None:
        rs = by.get((variant, cid))
        return None if not rs else sum(r["passed"] for r in rs) * 2 > len(rs)  # majority of trials

    out: dict[str, Any] = {"variants": {}, "cases": len(cases), "per_case": [], "regressions": [],
                           "critical_failures": [], "improvements": [],
                           "independent_cases": sum(c["source"] == "independent" for c in cases),
                           "completed_at": datetime.now(UTC).isoformat()}
    for v in variants:
        rs = [r for r in rows if r["variant"] == v["key"]]
        out["variants"][v["key"]] = {
            "label": v["label"], "n": len(rs),
            "pass_rate": round(sum(r["passed"] for r in rs) / len(rs), 3) if rs else 0.0,
            "mean_score": round(sum(r["score"] for r in rs) / len(rs), 3) if rs else 0.0}
    for c in cases:
        cid = str(c["id"])
        cp, bp = case_pass("candidate", cid), case_pass("baseline", cid)
        out["per_case"].append({"case": c["name"], "case_id": cid, "kind": c["kind"], "critical": c["critical"],
                                "source": c["source"], "candidate": cp, "baseline": bp})
        if bp and cp is False:
            out["regressions"].append({"case": c["name"], "critical": c["critical"]})
        if bp is False and cp:
            out["improvements"].append(c["name"])
        if c["critical"] and cp is False:
            out["critical_failures"].append(c["name"])
    return out


def _jsonb(v: Any) -> Jsonb:
    return Jsonb(v, dumps=lambda x: json.dumps(x, default=str))
