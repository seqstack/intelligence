"""Skill Factory jobs (design §5): author a candidate, author independent test cases.

A skill is written on request, from a wiki page (by the owner or, while the queue is idle, by itself), or rewritten
when claims it relies on changed. With automatic skills on, each candidate goes straight on to its test, and the test
decides (``skills.auto_decide``); nothing waits for approval."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from intelligence.jobs.context import B, Interrupted, JobContext, S, SA, enum, obj, structured_profile
from intelligence.services import GateError, inbox, library, wiki
from intelligence.services import skills as skill_svc

CASE = obj({
    "name": S,
    "kind": enum("representative", "negative", "boundary", "held_out"),
    "input": S,
    "must_include": SA,
    "must_not_include": SA,
    "rubric": SA,
    "critical": B,
})

AUTHOR_SCHEMA = obj({
    "decision": enum("create", "reuse_existing", "no_skill"),
    "reuse_slug": S,
    "rationale": S,
    "name": S,
    "slug": S,
    "description": S,
    "capabilities": SA,
    "instructions": S,
    "applicability": S,
    "exclusions": S,
    "inputs": S,
    "outputs": S,
    "permitted_tools": {"type": "array", "items": enum("WebSearch", "WebFetch")},
    "claim_version_ids": SA,
    "unbacked": SA,
    "test_cases": {"type": "array", "items": CASE},
})

AUTHOR_PROMPT = """You are the skill author for the workspace "{ws_name}" ({ws_desc}).

A skill is a reusable procedure (Agent Skills SKILL.md body) that another agent will follow on a future task.
Write it from the approved knowledge below. Requirements:
- Instructions are a concrete procedure: steps, decision points, what to check, the output format. No essays.
- Ground each step in the approved claims; list the claim_version_ids you relied on (only ids given below).
- State applicability (when to use) and exclusions (when NOT to use; known limitations).
- permitted_tools: only WebSearch/WebFetch, and only if the procedure genuinely needs live lookups. Prefer none.
- capabilities: 1-3 short lowercase tags for the task family. If the skill fits one of this workspace's
  established capability tags ({caps}), include it: that attaches the workspace's evaluation library.
- test_cases: 3-6 self-contained cases (the input must include all data needed, e.g. inline HTML or a design
  table), including at least one negative case (the skill should decline or report "not applicable") and one
  boundary case. must_include / must_not_include are short case-insensitive phrases checked literally;
  rubric items are judged by a grader. Mark critical=true for cases where a wrong answer would cause harm.
- If an existing skill below already covers this request, choose decision "reuse_existing" with its slug and
  explain; otherwise "create" (leave reuse_slug empty).
- If the knowledge does not support a concrete task an agent could carry out for the owner (audit, review,
  diagnose, compare, choose, design, plan, apply a method to a case), choose decision "no_skill" and say
  why in rationale. A page of loose facts is not a skill; do not invent steps the claims do not support.
- Do not write a fact-checker (a skill whose task is to check, verify or review statements or claims about the
  subject) unless the request asks for exactly that: the encyclopedia already says which statements hold. Write a
  method someone applies to their own case instead; if the claims support none, choose "no_skill".
- unbacked: only for a skill from a conversation, the conversation's facts that no claim below backs; else [].
{context}
Request:
{request}

Approved knowledge (claim_version_id: statement [scope] (limitations)):
{claims}

Existing skills in this workspace:
{existing}"""


def _claims_for(ctx: JobContext, request: str, ids: list[str]) -> list[dict[str, Any]]:
    if ids:
        return ctx.conn.execute(
            """SELECT cv.id, cv.statement, cv.scope, cv.limitations FROM claim_version cv JOIN claim c
               ON c.id = cv.claim_id WHERE c.workspace_id = %s AND (cv.id = ANY(%s::uuid[])
               OR c.id = ANY(%s::uuid[])) AND cv.status IN ('provisional','reviewed')""",
            (ctx.ws, ids, ids)).fetchall()
    return ctx.conn.execute(
        """WITH cur AS (SELECT DISTINCT ON (cv.claim_id) cv.* FROM claim_version cv JOIN claim c
                        ON c.id = cv.claim_id WHERE c.workspace_id = %(ws)s ORDER BY cv.claim_id, cv.version DESC)
           SELECT id, statement, scope, limitations FROM cur WHERE status IN ('provisional','reviewed')
           ORDER BY (tsv @@ plainto_tsquery('simple', %(q)s)) DESC,
                    word_similarity(%(q)s, statement) DESC LIMIT 40""",
        {"ws": ctx.ws, "q": request}).fetchall()


TOPIC_CONTEXT = """
This request comes from the wiki page "{title}"{summary}. Write the skill a reader of that page would want to run
on their own material, grounded in the page's claims below. Name it after the task, not after the page.
"""

REVISE_CONTEXT = """
You are REWRITING the existing skill "{name}" (slug {slug}) because claims it relied on changed:
{reasons}
Its version in use:
<description>{description}</description>
<instructions>
{instructions}
</instructions>
Use when: {applicability}
Do not use when: {exclusions}

Keep what the current knowledge below still supports, change what the changed claims change, and drop steps whose
claims are gone. Keep the name. Choose "create" for the rewrite (reuse_existing does not apply), or "no_skill" if
what is left no longer supports a useful procedure.
"""


OWNER_CHANGE_CONTEXT = """
You are CHANGING the existing skill "{name}" (slug {slug}) because its owner asked for this change:
<change>{change}</change>
Its current version:
<description>{description}</description>
<instructions>
{instructions}
</instructions>
Use when: {applicability}
Do not use when: {exclusions}

Make the change the owner asked for and keep everything else as it is, unless the change makes another part wrong.
Ground any new step in the knowledge below; if the knowledge doesn't support what was asked, make the part you can
and say in the rationale what is missing. Keep the name. Choose "create" (reuse_existing does not apply).
"""


THREAD_CONTEXT = """
This skill comes from a conversation in which the owner and Claude worked out a procedure. Write that procedure as a
skill: its steps come from the conversation, not only from the claims, so a step needs a claim only where it states
a fact about the world.
<procedure name="{name}">
{steps}
</procedure>
Use when: {use_when}
Do not use when: {not_when}
What it takes: {inputs}
What it gives: {outputs}

The owner's own rules, which the steps use as they are (they need no claim):
{rules}

The facts the conversation relied on were checked against sources, and those that held are in the approved knowledge
below. Ground every step that states a fact (a number, a threshold, how a method behaves, a named result) in those
claims and list their ids. A fact from the conversation that no claim below backs is unconfirmed: leave it out of
the steps, or state it in them as unconfirmed, and list it in unbacked. The conversation's facts:
{facts}
Choose "create" unless an existing skill below already does exactly this. Choose "no_skill" only if the procedure
falls apart without its unconfirmed facts.
"""

WAITING = ("queued", "running", "paused", "cancel_requested", "consolidating", "verifying")


def _from_thread(ctx: JobContext, inp: dict[str, Any]) -> tuple[list[str], int]:
    """Wait until the conversation's facts are checked; then the current versions of the claims they became, and how
    many of the checked findings were not published."""
    waits = [j for j in inp.get("wait_for") or [] if j]
    if waits and ctx.conn.execute("SELECT EXISTS (SELECT 1 FROM research_job WHERE id = ANY(%s::uuid[]) "
                                  "AND status = ANY(%s))", (waits, list(WAITING))).fetchone()["exists"]:
        # Not an attempt: the job goes back in the queue until its facts are checked.
        ctx.conn.execute("UPDATE research_job SET attempts = greatest(attempts - 1, 0) WHERE id = %s", (ctx.id,))
        raise Interrupted("queued", "waiting for its facts to be checked", datetime.now(UTC) + timedelta(minutes=2))
    if not waits:
        return [], 0
    rows = ctx.conn.execute(
        """SELECT f.review_status, cur.id AS cur, cur.status FROM finding f
           LEFT JOIN claim_version cv ON cv.id = f.claim_version_id
           LEFT JOIN LATERAL (SELECT id, status FROM claim_version x WHERE x.claim_id = cv.claim_id
                              ORDER BY version DESC LIMIT 1) cur ON true
           WHERE f.job_id = ANY(%s::uuid[]) AND f.duplicate_of IS NULL""", (waits,)).fetchall()
    ids = list(dict.fromkeys(str(r["cur"]) for r in rows if r["review_status"] == "accepted" and r["cur"]
                             and r["status"] in ("provisional", "reviewed")))
    return ids, sum(r["review_status"] == "rejected" for r in rows)


def _revision(ctx: JobContext, skill_id: str) -> tuple[dict[str, Any] | None, list[str]]:
    """The skill to rewrite with its version in use, and the current versions of the claims behind it (those it
    depends on that still stand, and those of the pages it was written from)."""
    # The version in use, or the newest when none passed its test yet (the owner may still ask for a change).
    s = ctx.conn.execute("""SELECT s.*, sv.id AS vid, sv.description, sv.instructions, sv.applicability,
                                   sv.exclusions, sv.inputs, sv.outputs, sv.permitted_tools
                            FROM skill s JOIN skill_version sv ON sv.skill_id = s.id
                            WHERE s.id = %s AND s.workspace_id = %s
                            ORDER BY sv.id = s.active_version_id DESC NULLS LAST, sv.version DESC LIMIT 1""",
                         (skill_id, ctx.ws)).fetchone()
    if s is None:
        return None, []
    ids = [str(r["id"]) for r in ctx.conn.execute(
        """WITH claims AS (
               SELECT cv.claim_id FROM skill_dependency d JOIN claim_version cv ON cv.id = d.claim_version_id
               WHERE d.skill_version_id = %(v)s
               UNION SELECT ct.claim_id FROM skill_topic st JOIN claim_topic ct ON ct.topic_id = st.topic_id
               WHERE st.skill_id = %(s)s AND st.reason = 'written')
           SELECT cur.id FROM claims JOIN LATERAL (SELECT id, status FROM claim_version x WHERE x.claim_id = claims.claim_id
                                                   ORDER BY version DESC LIMIT 1) cur ON true
           WHERE cur.status IN ('provisional', 'reviewed')""", {"v": s["vid"], "s": s["id"]})]
    return s, ids


async def skill_author(ctx: JobContext) -> tuple[str, str | None]:
    inp = ctx.job["input"] or {}
    request = ctx.job["prompt"]
    context = ""
    revise = topic = None
    if inp.get("revise_skill_id"):
        revise, ids = _revision(ctx, inp["revise_skill_id"])
        if revise is None:
            return "completed", "the skill is no longer in use; nothing to rewrite"
        if revise["retired_at"]:
            return "completed", "the skill was retired meanwhile; nothing to rewrite"
        reasons = "\n".join(f"- {r}" for r in inp.get("reasons") or []) or "- (not recorded)"
        context = (OWNER_CHANGE_CONTEXT if inp.get("owner_change") else REVISE_CONTEXT).format(
            change=inp.get("owner_change") or "", name=revise["name"], slug=revise["slug"], reasons=reasons,
            description=revise["description"], instructions=revise["instructions"],
            applicability=revise["applicability"] or "-", exclusions=revise["exclusions"] or "-")
        claims = _claims_for(ctx, request, ids) if ids else []
        if inp.get("owner_change"):  # what was asked may need facts the skill doesn't use yet
            have = {str(c["id"]) for c in claims}
            claims += [c for c in _claims_for(ctx, inp["owner_change"], [])[:20] if str(c["id"]) not in have]
        elif not claims:
            return _no_skill(ctx, inp, revise, None, "none of the claims it relied on stand any more")
    elif inp.get("from_thread"):
        ids, _ = _from_thread(ctx, inp)
        context = THREAD_CONTEXT.format(
            name=inp.get("name") or request, steps=inp.get("steps_md") or "", use_when=inp.get("use_when") or "-",
            not_when=inp.get("not_when") or "-", inputs=inp.get("inputs") or "-", outputs=inp.get("outputs") or "-",
            rules="\n".join(f"- {r}" for r in inp.get("judgements") or []) or "(none)",
            facts="\n".join(f"- {f}" for f in inp.get("facts") or []) or "(none)")
        claims = _claims_for(ctx, request, ids) if ids else []
        have = {str(c["id"]) for c in claims}
        claims += [c for c in _claims_for(ctx, f"{inp.get('name') or ''} {request}", [])[:12]
                   if str(c["id"]) not in have]
    elif inp.get("topic_id"):
        topic = ctx.conn.execute("SELECT * FROM topic WHERE id = %s AND workspace_id = %s",
                                 (inp["topic_id"], ctx.ws)).fetchone()
        if topic is None:
            raise _fail("the wiki page no longer exists")
        context = TOPIC_CONTEXT.format(title=topic["title"],
                                       summary=f" ({topic['summary']})" if topic["summary"] else "")
        ids = [str(c["version_id"]) for c in wiki.topic_claims(ctx.conn, topic["id"])]
        claims = _claims_for(ctx, request, ids) if ids else []
    else:
        claims = _claims_for(ctx, request, inp.get("claim_ids") or [])
    if not claims and not inp.get("from_thread"):  # a procedure from a conversation may rest on no facts
        if topic is not None:
            library.note_topic(ctx.conn, topic["id"], outcome="none", note="the page has no current claims")
        raise _fail("no approved claims in this workspace to ground a skill; accept findings first")
    existing = [] if revise else skill_svc.similar_skills(ctx.conn, ctx.ws, f"{request} {(topic or {}).get('title', '')}")
    caps = ", ".join((ctx.workspace.get("config") or {}).get("capabilities", [])) or "audit, review"
    prompt = AUTHOR_PROMPT.format(
        ws_name=ctx.workspace["name"], ws_desc=ctx.workspace["description"], request=request, caps=caps,
        context=context,
        claims="\n".join(f"- {c['id']}: {c['statement']} [{c['scope'] or ''}] ({c['limitations'] or ''})"
                         for c in claims),
        existing="\n".join(f"- {s['slug']} v{s['version']}: {s['description']}" for s in existing) or "(none)")
    o = await ctx.session(prompt, structured_profile("skill_author", AUTHOR_SCHEMA, max_turns=4, budget=1.5,
                                                     effort="high"))
    ctx.ensure(o)
    spec = o.result.structured_output or {}
    if spec.get("decision") == "no_skill":
        return _no_skill(ctx, inp, revise, topic, spec.get("rationale") or "the claims describe no procedure")
    if spec.get("decision") == "reuse_existing" and not revise and not inp.get("force_create"):
        reused = ctx.conn.execute("SELECT id, name FROM skill WHERE workspace_id = %s AND slug = %s",
                                  (ctx.ws, spec.get("reuse_slug"))).fetchone()
        if topic is not None:
            if reused:
                library.link_topic(ctx.conn, reused["id"], topic["id"], "reused")
            library.note_topic(ctx.conn, topic["id"], outcome="reused" if reused else "none",
                               skill_id=str(reused["id"]) if reused else None, note=spec.get("rationale"))
        ctx.update(output={"decision": "reuse_existing", "slug": spec.get("reuse_slug"),
                           "rationale": spec.get("rationale")})
        return "completed", (f"the page is covered by {reused['name']}" if reused and topic is not None
                             else f"reuse existing skill {spec.get('reuse_slug')}")
    motive = {"findings": [], "claims": spec.get("claim_version_ids", []), "request": request}
    if topic is not None:
        motive["topic_id"] = str(topic["id"])
    if inp.get("from_thread"):
        motive.update(from_thread=inp["from_thread"], checked_by=inp.get("wait_for") or [],
                      unconfirmed=[u for u in spec.get("unbacked") or [] if u.strip()][:25],
                      rules=inp.get("judgements") or [])
        spec["name"] = spec.get("name") or inp.get("name")
    if revise is not None:
        motive.update(rewrite=True, reasons=inp.get("reasons") or [],
                      retire_on_failure=bool(inp.get("retire_on_failure")))
        spec["name"] = revise["name"]
        for k in ("inputs", "outputs"):
            spec[k] = spec.get(k) or revise[k]
    try:
        created = skill_svc.create_candidate(
            ctx.conn, ctx.ws, spec, author_job_id=ctx.id, claim_version_ids=spec.get("claim_version_ids"),
            cases=spec.get("test_cases"), case_source="author", motivated_by=motive, actor=f"agent:{ctx.id}",
            skill_id=revise["id"] if revise else None, parent_version_id=revise["vid"] if revise else None,
            origin="auto" if inp.get("auto") and not revise else "owner",
            topic_id=topic["id"] if topic is not None else None)
    except GateError as e:
        if revise is not None and "identical content" in str(e):
            skill_svc.record_no_change(ctx.conn, revise["id"], summary="The rewrite came out the same",
                                       rationale="Rewritten from the current claims; nothing in it changed.",
                                       evidence={"reasons": inp.get("reasons") or []}, reviewer=f"agent:{ctx.id}")
            return "completed", "the rewrite came out the same; the version in use stays"
        raise _fail(str(e)) from e
    ctx.update(output={"decision": "create", **{k: str(v) for k, v in created.items()}})
    if topic is not None:
        library.note_topic(ctx.conn, topic["id"], outcome="testing", skill_id=str(created["skill_id"]))
    if inp.get("independent_cases", True):
        ctx.enqueue("eval_author", f"Independent test cases for {spec['name']}",
                    {"skill_id": str(created["skill_id"]), "version_id": str(created["version_id"])})
    elif skill_svc.auto_enabled(ctx.conn, ctx.ws):
        skill_svc.queue_test(ctx.conn, created["version_id"], parent=ctx.id)
    return "completed", None


def _no_skill(ctx: JobContext, inp: dict[str, Any], revise: dict | None, topic: dict | None,
              why: str) -> tuple[str, str | None]:
    """The claims hold no procedure. A rewrite after a withdrawal retires the skill; any other rewrite keeps the
    version in use; a page remembers why it has no skill."""
    ctx.update(output={"decision": "no_skill", "rationale": why})
    if revise is not None:
        if inp.get("retire_on_failure"):
            skill_svc.retire(ctx.conn, revise["id"], f"Claims it relied on were withdrawn: {why}", actor=skill_svc.GATE)
            return "completed", f"retired: {why}"
        skill_svc.record_no_change(ctx.conn, revise["id"], summary="Kept after its claims changed",
                                   rationale=f"No better version could be written: {why}",
                                   evidence={"reasons": inp.get("reasons") or []}, reviewer=f"agent:{ctx.id}")
        return "completed", f"kept as it is: {why}"
    if topic is not None:
        library.note_topic(ctx.conn, topic["id"], outcome="none", note=why)
    return "completed", f"no skill: {why}"


EVAL_AUTHOR_SCHEMA = obj({"cases": {"type": "array", "items": CASE}})

EVAL_AUTHOR_PROMPT = """You write evaluation cases for a skill you have NOT seen. You only know what it is for.
Your cases test whether the skill does its job, so write them independently of any particular procedure.

Workspace: {ws_name} — {ws_desc}
Skill: {name}
Purpose: {description}
Use when: {applicability}
Do not use when: {exclusions}
Expected output: {outputs}

Write {n} self-contained cases (all data inline, e.g. HTML snippets, small tables, tasting notes) with known
correct answers: representative cases, at least one negative case (input outside the skill's scope: the right
answer declines or says not applicable), at least one boundary case, and one held_out case. Use synthetic
data only, never real personal data. must_include/must_not_include: short phrases checked literally and
case-insensitively (keep them unambiguous, e.g. a specific defect name); rubric: criteria a grader judges.
Mark critical=true where a wrong answer would mislead a user in a harmful way."""


async def eval_author(ctx: JobContext) -> tuple[str, str | None]:
    inp = ctx.job["input"] or {}
    v = ctx.conn.execute(
        """SELECT sv.*, s.name, s.capabilities, s.id AS sid FROM skill_version sv JOIN skill s ON s.id = sv.skill_id
           WHERE sv.id = %s""", (inp["version_id"],)).fetchone()
    prompt = EVAL_AUTHOR_PROMPT.format(ws_name=ctx.workspace["name"], ws_desc=ctx.workspace["description"],
                                       name=v["name"], description=v["description"], n=inp.get("n", 5),
                                       applicability=v["applicability"], exclusions=v["exclusions"],
                                       outputs=v["outputs"])
    o = await ctx.session(prompt, structured_profile("eval_author", EVAL_AUTHOR_SCHEMA, max_turns=3, budget=1.0))
    ctx.ensure(o)
    cap = (v["capabilities"] or [None])[0]
    ids = [skill_svc.add_case(ctx.conn, ctx.ws, v["sid"], {**c, "capability": cap}, source="independent",
                              source_ref=str(ctx.id))
           for c in (o.result.structured_output or {}).get("cases", [])]
    ctx.update(output={"cases": [str(i) for i in ids]})
    if skill_svc.auto_enabled(ctx.conn, ctx.ws):
        if v["status"] == "candidate":  # the test decides; nothing waits for approval
            skill_svc.queue_test(ctx.conn, v["id"], parent=ctx.id)
    else:
        inbox.add(ctx.conn, ctx.ws, "skill_candidate", "skill_version", v["id"],
                  f"Skill candidate: {v['name']} v{v['version']}", independent_cases=len(ids))
    return "completed", None



def _fail(msg: str) -> Interrupted:
    return Interrupted("failed", msg)
