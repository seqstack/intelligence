"""Governance rules of the learning loop, tested without Claude sessions."""

from datetime import UTC, datetime, timedelta

import anyio
import pytest
from psycopg.types.json import Jsonb

from intelligence.db import repo
from intelligence.jobs import evaluation as ev
from intelligence.seed import run_seed
from intelligence.services import GateError, inbox, knowledge, memory, principles, reflections, skills

BUNDLE = {"task_id": "t1", "status": "completed", "findings": [
    {"statement": "A product page with a robots noindex directive is excluded from the index.",
     "evidence": [{"url": "https://developers.google.com/search/docs/crawling-indexing/block-indexing",
                   "locator": "Overview", "relation": "supports"}], "verification_status": "pending"},
    {"statement": "Product rich results need offers, review or aggregateRating.",
     "evidence": [{"url": "https://developers.google.com/search/docs/appearance/structured-data/product",
                   "locator": "Required properties", "relation": "supports"}], "verification_status": "pending"},
]}

SPEC = {"name": "Product page audit", "description": "Audit a product page for indexability and structured data.",
        "instructions": "1. Check robots meta.\n2. Check canonical.\n3. Check Product JSON-LD.",
        "applicability": "Single product pages", "exclusions": "Category pages", "capabilities":
        ["product-page-audit"], "permitted_tools": ["WebFetch", "Bash"]}


@pytest.fixture
def ws(conn):
    run_seed(conn)
    return "ecommerce-seo"


def manual(conn, ws):
    """Automatic skills off: candidates wait in the inbox and the owner decides (the original Skill Factory path)."""
    conn.execute("""UPDATE workspace SET config = config || '{"auto_skills": false}' WHERE id = %s""", (ws,))


def claims_from_job(conn, ws):
    job = repo.enqueue_job(conn, ws, "seo basics")
    repo.stage_bundle(conn, job, ws, BUNDLE)
    out = [knowledge.accept_finding(conn, f["id"]) for f in
           conn.execute("SELECT id FROM finding WHERE job_id = %s ORDER BY ordinal", (job,))]
    return job, out


def fake_eval(conn, ws, version, *, cand=1.0, base=0.5, regressions=(), critical_failures=(), content_hash=None):
    v = conn.execute("SELECT * FROM skill_version WHERE id = %s", (version,)).fetchone()
    summary = {"cases": 4, "independent_cases": 1, "regressions": list(regressions),
               "critical_failures": list(critical_failures),
               "variants": {"candidate": {"pass_rate": cand, "mean_score": cand},
                            "baseline": {"pass_rate": base, "mean_score": base}}}
    return conn.execute(
        """INSERT INTO eval_run (workspace_id, subject_type, subject_id, skill_id, content_hash, variants, status,
               summary, finished_at) VALUES (%s,'skill_version',%s,%s,%s,'[]','completed',%s,now()) RETURNING id""",
        (ws, version, v["skill_id"], content_hash or v["content_hash"], Jsonb(summary))).fetchone()["id"]


def test_seed_loads_synthetic_library_and_capabilities(conn, ws):
    n = conn.execute("SELECT count(*) n FROM eval_case WHERE source = 'seed' AND synthetic").fetchone()["n"]
    assert n >= 18
    assert repo.get_workspace(conn, ws)["config"]["capabilities"] == ["product-page-audit"]
    run_seed(conn)
    assert conn.execute("SELECT count(*) n FROM eval_case").fetchone()["n"] == n
    assert conn.execute("SELECT count(*) n FROM research_job").fetchone()["n"] == 0


def test_accept_needs_evidence_and_uses_corrected_statement(conn, ws):
    job = repo.enqueue_job(conn, ws, "x")
    repo.stage_bundle(conn, job, ws, {"task_id": "t", "status": "completed", "findings": [
        {"statement": "Unsupported", "evidence": [], "verification_status": "pending"},
        {"statement": "Overbroad statement", "evidence": BUNDLE["findings"][0]["evidence"],
         "verification_status": "pending"}]})
    f0, f1 = conn.execute("SELECT id FROM finding WHERE job_id = %s ORDER BY ordinal", (job,)).fetchall()
    with pytest.raises(GateError):
        knowledge.accept_finding(conn, f0["id"])
    conn.execute("UPDATE finding SET verification = %s WHERE id = %s",
                 (Jsonb({"verdict": "partially_supported", "corrected_statement": "Narrow statement"}), f1["id"]))
    c = knowledge.accept_finding(conn, f1["id"])
    assert knowledge.get_claim(conn, c["claim_id"])["versions"][0]["statement"] == "Narrow statement"


def test_candidate_tools_are_restricted_and_library_cases_attached(conn, ws):
    manual(conn, ws)
    _, cl = claims_from_job(conn, ws)
    r = skills.create_candidate(conn, ws, SPEC, claim_version_ids=[str(cl[0]["claim_version_id"])],
                                cases=[{"name": "own case", "input": "x", "must_include": ["noindex"]}])
    v = conn.execute("SELECT * FROM skill_version WHERE id = %s", (r["version_id"],)).fetchone()
    assert v["permitted_tools"] == ["WebFetch"]  # Bash dropped
    s = skills.get_skill(conn, r["skill_id"])
    assert len(s["cases"]) >= 8  # 7 seed SEO cases + author case
    assert s["active_version_id"] is None and v["status"] == "candidate"
    assert any(i["kind"] == "skill_candidate" for i in inbox.list_open(conn, ws))
    with pytest.raises(GateError):  # identical content
        skills.create_candidate(conn, ws, SPEC, skill_id=r["skill_id"])


def test_publication_gate(conn, ws):
    _, cl = claims_from_job(conn, ws)
    r = skills.create_candidate(conn, ws, SPEC, claim_version_ids=[str(cl[0]["claim_version_id"])])
    vid = r["version_id"]
    with pytest.raises(GateError, match="publication blocked"):
        skills.review_version(conn, vid, decision="approve", rationale="looks good")
    fake_eval(conn, ws, vid, content_hash="stale")
    assert "different content" in skills.publication_gate(conn, vid)["reasons"][0]
    fake_eval(conn, ws, vid, critical_failures=["seo: noindex on product page"])
    with pytest.raises(GateError):
        skills.review_version(conn, vid, decision="approve", rationale="ok")
    fake_eval(conn, ws, vid, regressions=[{"case": "c", "critical": False}])
    with pytest.raises(GateError, match="rationale"):
        skills.review_version(conn, vid, decision="approve", rationale=" ")
    out = skills.review_version(conn, vid, decision="approve", rationale="beats baseline")
    assert out["decision"] == "adopted" and out["warnings"]
    s = skills.get_skill(conn, r["skill_id"])
    assert s["active_version_id"] == vid
    assert [d["decision"] for d in s["decisions"]] == ["adopted", "created"]


def test_rollback_and_impact_flagging(conn, ws):
    manual(conn, ws)
    _, cl = claims_from_job(conn, ws)
    r1 = skills.create_candidate(conn, ws, SPEC, claim_version_ids=[str(cl[0]["claim_version_id"])])
    fake_eval(conn, ws, r1["version_id"])
    skills.review_version(conn, r1["version_id"], decision="approve", rationale="v1")
    r2 = skills.create_candidate(conn, ws, {**SPEC, "instructions": SPEC["instructions"] + "\n4. Check price."},
                                 skill_id=r1["skill_id"], parent_version_id=r1["version_id"],
                                 claim_version_ids=[str(cl[0]["claim_version_id"])])
    fake_eval(conn, ws, r2["version_id"])
    skills.review_version(conn, r2["version_id"], decision="approve", rationale="v2")
    with pytest.raises(GateError):
        skills.deprecate(conn, r2["version_id"], "active")
    skills.rollback(conn, r1["skill_id"], r1["version_id"], "v2 caused false positives")
    assert skills.get_skill(conn, r1["skill_id"])["active_version_id"] == r1["version_id"]
    knowledge.revise_claim(conn, cl[0]["claim_id"], statement="Revised", rationale="new docs")
    items = [i for i in inbox.list_open(conn, ws) if i["kind"] == "impact"]
    assert len(items) == 1 and items[0]["object_id"] == r1["skill_id"]


def test_memory_is_workspace_scoped_and_corrections_append(conn, ws):
    m = memory.create(conn, "wine-sensory-analysis", title="Loves crisp riesling", provenance="user_reported",
                      feedback="prefers high acidity")
    assert memory.recall(conn, "wine-sensory-analysis", "riesling acidity")
    assert memory.recall(conn, ws, "riesling acidity") == []
    m2 = memory.correct(conn, m, {"feedback": "prefers high acidity and low alcohol"})
    current = memory.list_memories(conn, "wine-sensory-analysis")
    assert [x["id"] for x in current] == [m2]
    memory.delete(conn, m2)
    row = conn.execute("SELECT * FROM experience_memory WHERE id = %s", (m2,)).fetchone()
    assert row["deleted_at"] and row["feedback"] == "" and memory.list_memories(conn, "wine-sensory-analysis") == []


def _execution(conn, ws):
    _, cl = claims_from_job(conn, ws)
    r = skills.create_candidate(conn, ws, SPEC, claim_version_ids=[str(cl[0]["claim_version_id"])])
    fake_eval(conn, ws, r["version_id"])
    skills.review_version(conn, r["version_id"], decision="approve", rationale="ok")
    eid = conn.execute(
        """INSERT INTO skill_execution (workspace_id, skill_id, skill_version_id, input, output, content_hash)
           SELECT %s, skill_id, id, 'audit page', 'no problems', content_hash FROM skill_version WHERE id = %s
           RETURNING id""", (ws, r["version_id"])).fetchone()["id"]
    return r, eid


def test_feedback_creates_memory_and_suggests_reflection(conn, ws):
    r, eid = _execution(conn, ws)
    assert memory.record_feedback(conn, eid, verdict="accepted")["memory_id"] is None  # routine
    out = memory.record_feedback(conn, eid, verdict="corrected", correction="missed the noindex tag")
    assert out["memory_id"]
    sug = [i for i in inbox.list_open(conn, ws) if i["kind"] == "reflection_suggested"]
    assert sug and sug[0]["detail"]["memory_ids"] == [str(out["memory_id"])]


def _reflection(conn, ws, skill_id, action="revise_skill", proposal=None):
    return conn.execute(
        """INSERT INTO reflection (workspace_id, skill_id, trigger, assessment, attribution, recommended_action,
               proposal) VALUES (%s,%s,'test','Missed noindex','skill_instructions',%s,%s) RETURNING id""",
        (ws, skill_id, action, Jsonb(proposal or {}))).fetchone()["id"]


def test_reflection_actions(conn, ws):
    r, _ = _execution(conn, ws)
    rid = _reflection(conn, ws, r["skill_id"], proposal={
        "instructions": "1. Check robots meta FIRST.\n2. Canonical.\n3. JSON-LD.",
        "eval_cases": [{"name": "regression: noindex in header", "kind": "held_out", "input": "<meta noindex>",
                        "must_include": ["noindex"], "must_not_include": [], "rubric": [], "critical": True}]})
    out = reflections.act(conn, rid, "create_candidate", rationale="worth testing")
    v = conn.execute("SELECT * FROM skill_version WHERE id = %s", (out["version_id"],)).fetchone()
    assert v["parent_version_id"] == r["version_id"] and v["motivated_by"]["reflections"] == [str(rid)]
    assert conn.execute("SELECT count(*) n FROM eval_case WHERE source = 'reflection'").fetchone()["n"] == 1
    assert skills.get_skill(conn, r["skill_id"])["active_version_id"] == r["version_id"]  # nothing auto-published
    with pytest.raises(GateError):
        reflections.act(conn, rid, "no_change", rationale="again")
    rid2 = _reflection(conn, ws, r["skill_id"], "no_change")
    reflections.act(conn, rid2, "no_change", rationale="input was malformed")
    d = conn.execute("SELECT * FROM change_decision WHERE decision = 'no_change'").fetchone()
    assert d["evidence"]["reflections"] == [str(rid2)]


def test_principles_share_no_evidence_across_workspaces(conn, ws):
    p = principles.propose(conn, workspace_id=None, spec={"statement": "Prefer primary sources",
                           "triggering_conditions": "conflicting sources"},
                           evidence={"memories": ["secret-wine-memory"]})
    assert principles.approved_for(conn, ws) == []  # candidates are not retrieved
    out = principles.review(conn, p["version_id"], decision="approve", rationale="ok")
    assert out["warnings"] == ["approved without a completed experiment"]
    got = principles.approved_for(conn, ws)
    assert got and "evidence" not in got[0]
    wp = principles.propose(conn, workspace_id="wine-sensory-analysis", spec={"statement": "Ask about oak"},
                            evidence={"memories": ["m1"]})
    principles.review(conn, wp["version_id"], decision="approve", rationale="ok")
    assert [x["statement"] for x in principles.approved_for(conn, ws)] == ["Prefer primary sources"]
    listed = principles.list_principles(conn, ws)
    assert all(x["workspace_id"] in (None, ws) for x in listed)


def test_eval_checks_and_summary(conn, ws):
    lit = ev.check_literal("The page has a NOINDEX directive", {"must_include": ["noindex"],
                                                                "must_not_include": ["canonical"]})
    assert all(c["met"] for c in lit)
    _, cl = claims_from_job(conn, ws)
    r = skills.create_candidate(conn, ws, SPEC)
    cases = conn.execute("SELECT c.* FROM eval_case c JOIN skill_case sc ON sc.case_id = c.id WHERE sc.skill_id=%s "
                         "ORDER BY name LIMIT 2", (r["skill_id"],)).fetchall()
    run = conn.execute("""INSERT INTO eval_run (workspace_id, subject_type, subject_id, skill_id, variants)
                          VALUES (%s,'skill_version',%s,%s,'[]') RETURNING id""",
                       (ws, r["version_id"], r["skill_id"])).fetchone()["id"]
    for case, (cp, bp) in zip(cases, [(False, True), (True, False)]):
        for variant, passed in (("candidate", cp), ("baseline", bp)):
            conn.execute("INSERT INTO eval_result (run_id, variant, case_id, trial, output, passed, score, checks) "
                         "VALUES (%s,%s,%s,1,'',%s,%s,'[]')", (run, variant, case["id"], passed, float(passed)))
    s = ev.summarize(conn, run, [{"key": "candidate", "label": "c"}, {"key": "baseline", "label": "b"}], cases)
    assert s["regressions"][0]["case"] == cases[0]["name"] and s["improvements"] == [cases[1]["name"]]
    assert s["variants"]["candidate"]["pass_rate"] == 0.5
    assert s["critical_failures"] == ([cases[0]["name"]] if cases[0]["critical"] else [])


def test_skill_prompt_includes_principles_and_memories():
    v = {"name": "Audit", "version": 2, "description": "d", "instructions": "step", "applicability": "a",
         "exclusions": "", "outputs": ""}
    p = ev.skill_system_prompt(v, principles=[{"statement": "S", "triggering_conditions": "T",
                                              "recommended_judgment": "J", "exceptions": "E"}],
                               memories=[{"title": "M", "feedback": "F", "observation": ""}])
    assert "## Instructions" in p and "S When: T" in p and "M: F" in p and "Do not use when" not in p
    assert ev.skill_system_prompt(None) == ev.NO_SKILL


def test_worker_maps_interruptions(conn, ws, monkeypatch):
    from intelligence import worker
    from intelligence.jobs import HANDLERS, Interrupted

    until = datetime.now(UTC) + timedelta(hours=1)

    async def paused(ctx):
        raise Interrupted("paused", "rate limit: five_hour", until)

    async def broken(ctx):
        raise RuntimeError("bug")

    monkeypatch.setitem(HANDLERS, "reflection", paused)
    monkeypatch.setitem(HANDLERS, "skill_apply", broken)
    from intelligence.runtime import RateLimitMonitor
    mon = RateLimitMonitor(repo.PgRateLimitStore(conn))
    a = repo.enqueue_job(conn, ws, "r", kind="reflection", input={})
    job = repo.claim_next_job(conn, "w")
    assert anyio.run(worker.process_job, conn, job, mon) == "paused"
    j = repo.get_job(conn, a)
    assert j["attempts"] == 0 and j["run_after"] == until and j["status_reason"] == "rate limit: five_hour"
    b = repo.enqueue_job(conn, ws, "x", kind="skill_apply", input={})
    job = repo.claim_next_job(conn, "w")
    assert anyio.run(worker.process_job, conn, job, mon) == "failed"
    assert repo.get_job(conn, b)["status_reason"] == "RuntimeError: bug"
    assert any(i["kind"] == "job_failed" for i in inbox.list_open(conn, ws))


def test_domain_watches_disabled_by_default(conn, ws):
    from intelligence.worker import schedule_watches

    conn.execute("INSERT INTO domain_watch (workspace_id, query) VALUES (%s, 'product snippets')", (ws,))
    assert schedule_watches(conn) == 0
    conn.execute("UPDATE domain_watch SET enabled = true")
    assert schedule_watches(conn) == 1 and schedule_watches(conn) == 0  # not twice while due
    j = conn.execute("SELECT * FROM research_job WHERE kind = 'maintenance'").fetchone()
    assert j["mode"] == "quick" and j["input"]["watch_id"]


def _outcome(text="", structured=None):
    from types import SimpleNamespace as NS

    return NS(refused=None, halted_reason=None, cancelled=False, timed_out=False, final_text=text,
              result=NS(is_error=False, structured_output=structured, total_cost_usd=0.01, usage={}, result=text,
                        subtype="success", api_error_status=None, errors=None))


def test_evaluation_handler_with_stubbed_sessions(conn, ws, monkeypatch):
    from intelligence.jobs.context import JobContext
    from intelligence.runtime import RateLimitMonitor

    manual(conn, ws)
    r = skills.create_candidate(conn, ws, SPEC)
    calls = {"n": 0}

    async def fake_session(self, prompt, profile):
        calls["n"] += 1
        if calls["n"] == 5:
            raise Interrupted("paused", "rate limit", datetime.now(UTC))
        if profile.output_format:  # grader: everything met for label A only
            labels = [x.split('"')[1] for x in prompt.split("<response label=")[1:]]
            return _outcome(structured={"grades": [{"label": lab, "items": [
                {"criterion": "c", "met": lab == "A", "reason": "r"}]} for lab in labels]})
        system = profile.system_prompt or ""
        return _outcome("noindex canonical offers price cork" if "## Instructions" in system else "no idea")

    from intelligence.jobs import Interrupted
    monkeypatch.setattr(JobContext, "session", fake_session)
    monkeypatch.setattr(ev.random, "shuffle", lambda xs: None)  # label A = candidate, deterministic
    jid = repo.enqueue_job(conn, ws, "eval", kind="evaluation", input={
        "subject_type": "skill_version", "subject_id": str(r["version_id"]), "skill_id": str(r["skill_id"])})
    job = repo.claim_next_job(conn, "w")
    ctx = JobContext(conn, job, repo.get_workspace(conn, ws), RateLimitMonitor(repo.PgRateLimitStore(conn)))
    with pytest.raises(Interrupted):
        anyio.run(HANDLERS_eval, ctx)
    done = conn.execute("SELECT count(*) n FROM eval_result").fetchone()["n"]
    assert done == 2  # first case fully scored before the pause
    ctx.job = repo.get_job(conn, jid)
    status, _ = anyio.run(HANDLERS_eval, ctx)
    assert status == "completed"
    run = conn.execute("SELECT * FROM eval_run WHERE job_id = %s", (jid,)).fetchone()
    n_cases = conn.execute("SELECT count(*) n FROM skill_case WHERE skill_id = %s", (r["skill_id"],)).fetchone()["n"]
    assert run["status"] == "completed" and run["summary"]["cases"] == n_cases
    assert conn.execute("SELECT count(*) n FROM eval_result WHERE run_id = %s", (run["id"],)).fetchone()["n"] == 2 * n_cases
    v = run["summary"]["variants"]
    assert v["candidate"]["mean_score"] > v["baseline"]["mean_score"]
    open_kinds = [i["kind"] for i in inbox.list_open(conn, ws) if i["object_id"] == r["version_id"]]
    assert open_kinds == ["evaluation"]  # one decision, one item


def test_an_evaluation_retried_carries_on_and_a_case_over_budget_only_fails_that_case(conn, ws, monkeypatch):
    from types import SimpleNamespace as NS

    from intelligence.jobs import Interrupted
    from intelligence.jobs.context import JobContext, failure_reason
    from intelligence.runtime import RateLimitMonitor

    manual(conn, ws)
    r = skills.create_candidate(conn, ws, SPEC)
    calls = {"n": 0, "stop_at": 4}  # candidate, baseline, grader for case 1; stop on case 2

    async def fake_session(self, prompt, profile):
        calls["n"] += 1
        if calls["n"] == calls["stop_at"]:
            raise Interrupted("failed", "worker stopped")
        if profile.output_format:
            labels = [x.split('"')[1] for x in prompt.split("<response label=")[1:]]
            return _outcome(structured={"grades": [{"label": lab, "items": [
                {"criterion": "c", "met": True, "reason": "r"}]} for lab in labels]})
        if "## Instructions" in (profile.system_prompt or ""):  # the candidate runs out of budget every time
            o = _outcome("I'll check the workspace first.")
            o.result = NS(**{**vars(o.result), "is_error": True, "subtype": "error_max_budget_usd",
                             "errors": ["Reached maximum budget ($0.6)"]})
            return o
        return _outcome("noindex canonical offers price cork")

    monkeypatch.setattr(JobContext, "session", fake_session)
    monkeypatch.setattr(ev.random, "shuffle", lambda xs: None)
    inp = {"subject_type": "skill_version", "subject_id": str(r["version_id"]), "skill_id": str(r["skill_id"])}
    first = repo.enqueue_job(conn, ws, "eval", kind="evaluation", input=inp)
    monitor = RateLimitMonitor(repo.PgRateLimitStore(conn))
    ctx = JobContext(conn, repo.claim_next_job(conn, "w"), repo.get_workspace(conn, ws), monitor)
    with pytest.raises(Interrupted):
        anyio.run(HANDLERS_eval, ctx)
    conn.execute("UPDATE eval_run SET status = 'failed' WHERE job_id = %s", (first,))
    conn.execute("UPDATE research_job SET status = 'failed' WHERE id = %s", (first,))
    scored = conn.execute("SELECT count(*) n FROM eval_result").fetchone()["n"]
    assert scored == 2  # the first case, its candidate over budget, was scored rather than ending the run

    calls["stop_at"] = -1
    retry = repo.enqueue_job(conn, ws, "eval", kind="evaluation", input=inp, parent_job_id=first)
    ctx = JobContext(conn, repo.claim_next_job(conn, "w"), repo.get_workspace(conn, ws), monitor)
    status, _ = anyio.run(HANDLERS_eval, ctx)
    assert status == "completed"
    run = conn.execute("SELECT * FROM eval_run WHERE job_id = %s", (retry,)).fetchone()
    assert conn.execute("SELECT count(*) n FROM eval_run").fetchone()["n"] == 1  # the same run, carried on
    n_cases = conn.execute("SELECT count(*) n FROM skill_case WHERE skill_id = %s", (r["skill_id"],)).fetchone()["n"]
    assert conn.execute("SELECT count(*) n FROM eval_result WHERE run_id = %s", (run["id"],)).fetchone()["n"] == 2 * n_cases
    assert run["summary"]["variants"]["candidate"]["pass_rate"] == 0
    limit = conn.execute("SELECT checks FROM eval_result WHERE run_id = %s AND variant = 'candidate' LIMIT 1",
                         (run["id"],)).fetchone()["checks"][-1]
    assert limit["type"] == "limit" and not limit["met"]
    assert failure_reason("error_max_budget_usd", ["Reached maximum budget ($0.6)"]) == \
        "a session reached its spending limit ($0.6)"


async def HANDLERS_eval(ctx):
    from intelligence.jobs import HANDLERS

    return await HANDLERS["evaluation"](ctx)
