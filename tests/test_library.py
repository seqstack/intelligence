"""Skills without approval steps: the test decides, pages show skills, stars and use rank them, idle time writes them,
and changed claims rewrite or retire them. Tested without Claude sessions."""

from datetime import UTC, datetime

import anyio
import pytest
from fastapi.testclient import TestClient

from intelligence.db import repo
from intelligence.jobs import skills as skill_jobs
from intelligence.jobs.context import JobContext
from intelligence.runtime import RateLimitMonitor
from intelligence.seed import run_seed
from intelligence.services import inbox, knowledge, library, skills, wiki
from tests.conftest import TEST_DSN
from tests.test_services import SPEC, _outcome, fake_eval, manual

WS = "ecommerce-seo"


@pytest.fixture
def ws(conn):
    run_seed(conn)
    return WS


def make_claims(conn, ws, n, tag="seo"):
    """n accepted claims, with every job they caused marked done so the queue is idle."""
    job = repo.enqueue_job(conn, ws, f"{tag} basics")
    repo.stage_bundle(conn, job, ws, {"task_id": f"t-{tag}", "status": "completed", "findings": [
        {"statement": f"{tag} fact number {i}: product pages need check {i} to be indexed well.",
         "evidence": [{"url": f"https://developers.google.com/search/docs/{tag}/{i}", "locator": "Overview",
                       "relation": "supports"}], "verification_status": "pending"} for i in range(n)]})
    out = [knowledge.accept_finding(conn, f["id"]) for f in
           conn.execute("SELECT id FROM finding WHERE job_id = %s ORDER BY ordinal", (job,))]
    idle(conn)
    return out


def idle(conn):
    conn.execute("UPDATE research_job SET status = 'completed' WHERE status NOT IN ('completed','failed','cancelled')")


def page(conn, ws, title, claims, *, parent=None, article=True):
    tid = wiki.create_topic(conn, ws, title, parent_id=parent)
    for c in claims:
        wiki.assign_claim(conn, tid, c["claim_id"])
    if article:
        conn.execute("INSERT INTO topic_article (topic_id, version, body_md, claim_version_ids) VALUES (%s,1,'x',%s)",
                     (tid, [c["claim_version_id"] for c in claims]))
    idle(conn)
    return tid


def live_skill(conn, ws, claims, name="Product page audit", **extra):
    r = skills.create_candidate(conn, ws, {**SPEC, "name": name, **extra},
                                claim_version_ids=[str(c["claim_version_id"]) for c in claims])
    fake_eval(conn, ws, r["version_id"])
    assert skills.auto_decide(conn, r["version_id"])["outcome"] == "live"
    return r


# --------------------------------------------------------------------------- the test decides

def test_the_test_decides_without_an_approval_step(conn, ws):
    cl = make_claims(conn, ws, 2)
    r = skills.create_candidate(conn, ws, SPEC, claim_version_ids=[str(cl[0]["claim_version_id"])])
    assert not [i for i in inbox.list_open(conn, ws) if i["kind"] == "skill_candidate"]  # nothing waits for you
    assert skills.auto_decide(conn, r["version_id"]) is None  # never decided before its test
    fake_eval(conn, ws, r["version_id"], cand=1.0, base=0.5)
    out = skills.auto_decide(conn, r["version_id"])
    assert out["outcome"] == "live" and "Claude without it 50%" in out["rationale"]
    s = skills.get_skill(conn, r["skill_id"])
    assert s["active_version_id"] == r["version_id"]
    assert (s["decisions"][0]["decision"], s["decisions"][0]["decided_by"]) == ("adopted", "gate")

    # a new version that does worse than the one in use is set aside, and the one in use stays
    r2 = skills.create_candidate(conn, ws, {**SPEC, "instructions": SPEC["instructions"] + "\n4. Guess."},
                                 skill_id=r["skill_id"], parent_version_id=r["version_id"])
    fake_eval(conn, ws, r2["version_id"], cand=0.4, base=0.6)
    out = skills.auto_decide(conn, r2["version_id"])
    assert out["outcome"] == "failed" and "the version in use 60%" in out["rationale"]
    assert skills.get_skill(conn, r["skill_id"])["active_version_id"] == r["version_id"]
    # a must-pass failure is set aside even when the pass rate is higher
    r3 = skills.create_candidate(conn, ws, {**SPEC, "instructions": SPEC["instructions"] + "\n5. Check GTIN."},
                                 skill_id=r["skill_id"], parent_version_id=r["version_id"])
    fake_eval(conn, ws, r3["version_id"], cand=0.9, base=0.6, critical_failures=["noindex page"])
    assert skills.auto_decide(conn, r3["version_id"])["outcome"] == "failed"
    assert not [i for i in inbox.list_open(conn, ws) if i["kind"] in ("skill_candidate", "evaluation")]


def test_with_automatic_skills_off_the_owner_decides(conn, ws):
    manual(conn, ws)
    r = skills.create_candidate(conn, ws, SPEC)
    fake_eval(conn, ws, r["version_id"])
    assert skills.auto_decide(conn, r["version_id"]) is None
    assert any(i["kind"] == "skill_candidate" for i in inbox.list_open(conn, ws))


# --------------------------------------------------------------------------- claims change

def test_changed_claims_rewrite_the_skill_and_a_withdrawal_can_retire_it(conn, ws):
    cl = make_claims(conn, ws, 2)
    r = live_skill(conn, ws, cl)
    knowledge.revise_claim(conn, cl[0]["claim_id"], statement="Revised wording", rationale="new docs")
    jobs = conn.execute("SELECT * FROM research_job WHERE kind = 'skill_author' AND status = 'queued'").fetchall()
    assert len(jobs) == 1 and jobs[0]["input"]["revise_skill_id"] == str(r["skill_id"])
    assert jobs[0]["input"]["retire_on_failure"] is False and jobs[0]["run_after"] > datetime.now(UTC)  # debounced
    assert not [i for i in inbox.list_open(conn, ws) if i["kind"] == "impact"]
    knowledge.revise_claim(conn, cl[1]["claim_id"], statement="", rationale="retracted", withdraw=True)
    jobs = conn.execute("SELECT * FROM research_job WHERE kind = 'skill_author' AND status = 'queued'").fetchall()
    assert len(jobs) == 1 and jobs[0]["input"]["retire_on_failure"] is True and len(jobs[0]["input"]["reasons"]) == 2

    # the rewrite does not pass its test: after a withdrawal that retires the skill
    r2 = skills.create_candidate(conn, ws, {**SPEC, "instructions": "1. Something else."}, skill_id=r["skill_id"],
                                 parent_version_id=r["version_id"], motivated_by={"retire_on_failure": True})
    fake_eval(conn, ws, r2["version_id"], cand=0.2, base=0.8)
    assert skills.auto_decide(conn, r2["version_id"])["outcome"] == "failed"
    s = skills.get_skill(conn, r["skill_id"])
    assert s["retired_at"] and [d["decision"] for d in s["decisions"]][:2] == ["retired", "rejected"]
    assert library.library(conn, ws)[0]["state"] == "retired"
    knowledge.revise_claim(conn, cl[0]["claim_id"], statement="Revised again", rationale="x")  # retired: left alone
    assert conn.execute("SELECT count(*) n FROM research_job WHERE kind = 'skill_author'").fetchone()["n"] == 1
    skills.restore(conn, r["skill_id"])
    assert skills.get_skill(conn, r["skill_id"])["retired_at"] is None


def test_with_automatic_skills_off_a_changed_claim_asks_for_impact_review(conn, ws):
    cl = make_claims(conn, ws, 1)
    r = live_skill(conn, ws, cl)
    manual(conn, ws)
    knowledge.revise_claim(conn, cl[0]["claim_id"], statement="Revised", rationale="new docs")
    assert [i["object_id"] for i in inbox.list_open(conn, ws) if i["kind"] == "impact"] == [r["skill_id"]]
    assert not conn.execute("SELECT 1 FROM research_job WHERE kind = 'skill_author'").fetchone()


# --------------------------------------------------------------------------- the library

def test_stars_and_use_rank_skills_and_search_finds_them(conn, ws):
    cl = make_claims(conn, ws, 2)
    a = live_skill(conn, ws, cl[:1], name="Structured data check", description="Check Product structured data.")
    b = live_skill(conn, ws, cl[1:], name="Indexing audit", description="Find why pages are not indexed.")
    assert {r["id"] for r in library.library(conn, ws) if r["new"]} == {a["skill_id"], b["skill_id"]}
    skills.set_favorite(conn, b["skill_id"], True)
    assert [r["id"] for r in library.library(conn, ws)][:2] == [b["skill_id"], a["skill_id"]]
    for verdict in ("accepted", "accepted", "accepted"):  # a skill you use and keep catches up with a star
        eid = conn.execute(
            """INSERT INTO skill_execution (workspace_id, skill_id, skill_version_id, input, output, content_hash)
               SELECT %s, skill_id, id, 'x', 'y', content_hash FROM skill_version WHERE id = %s RETURNING id""",
            (ws, a["version_id"])).fetchone()["id"]
        conn.execute("INSERT INTO feedback (execution_id, verdict) VALUES (%s,%s)", (eid, verdict))
    rows = {r["id"]: r for r in library.library(conn, ws)}
    assert rows[a["skill_id"]]["runs"] == 3 and rows[a["skill_id"]]["kept"] == 3 and not rows[a["skill_id"]]["new"]
    assert rows[a["skill_id"]]["score"] > rows[b["skill_id"]]["score"] - 60  # use counts, the star still leads
    assert [r["name"] for r in library.library(conn, ws, q="structured")] == ["Structured data check"]
    assert [r["name"] for r in library.library(conn, None, q="indexed pages")] == ["Indexing audit"]  # all subjects

    # no star and no run for three months: dormant, out of the ranking but still found
    conn.execute("UPDATE skill SET created_at = now() - interval '200 days' WHERE id = %s", (b["skill_id"],))
    conn.execute("UPDATE skill_version SET created_at = now() - interval '200 days' WHERE skill_id = %s", (b["skill_id"],))
    skills.set_favorite(conn, b["skill_id"], False)
    rows = library.library(conn, ws)
    assert rows[-1]["id"] == b["skill_id"] and rows[-1]["dormant"]
    assert library.library(conn, ws, q="indexing")[0]["dormant"]


def test_a_page_shows_its_skills_and_those_of_the_pages_under_it(conn, ws):
    cl = make_claims(conn, ws, 4)
    parent = page(conn, ws, "Indexing", cl[:2])
    child = page(conn, ws, "Robots directives", cl[2:], parent=parent)
    r = live_skill(conn, ws, cl[2:3])  # relies on a claim of the child page
    here = library.for_topic(conn, child)
    assert [s["id"] for s in here["skills"]] == [r["skill_id"]] and here["skills"][0]["from_page"] is None
    above = library.for_topic(conn, parent)
    assert above["skills"][0]["from_page"]["title"] == "Robots directives"
    assert wiki.get_topic(conn, parent)["skills"][0]["id"] == r["skill_id"]
    skills.retire(conn, r["skill_id"], "not useful")
    assert library.for_topic(conn, child)["skills"] == []  # retired skills are never offered


# --------------------------------------------------------------------------- written by itself

def test_skills_are_written_from_pages_only_while_the_queue_is_idle(conn, ws, monkeypatch):
    cl = make_claims(conn, ws, 9)
    small = page(conn, ws, "Small page", cl[:3])
    full = page(conn, ws, "Product structured data", cl[3:9])
    assert [t["id"] for t in library.candidate_topics(conn)] == [full]  # fewer than 6 claims: not yet
    jid = library.schedule_skills(conn)
    job = repo.get_job(conn, jid)
    assert job["kind"] == "skill_author" and job["input"] == {"topic_id": str(full), "auto": True,
                                                              "independent_cases": True}
    check = conn.execute("SELECT skill_check FROM topic WHERE id = %s", (full,)).fetchone()["skill_check"]
    assert check["outcome"] == "writing" and check["claims"] == 6
    assert library.schedule_skills(conn) is None  # something waits: not idle
    idle(conn)
    assert library.schedule_skills(conn) is None  # looked at already, and it has not grown
    assert small not in [t["id"] for t in library.candidate_topics(conn)]

    more = make_claims(conn, ws, 6, tag="wine")
    other = page(conn, ws, "Another page", more)
    monkeypatch.setattr(library, "PER_DAY", 1)
    assert library.schedule_skills(conn) is None  # today's one is done
    monkeypatch.setattr(library, "PER_DAY", 4)
    conn.execute("""UPDATE workspace SET config = config || '{"auto_skills": false}' WHERE id = %s""", (ws,))
    assert library.schedule_skills(conn) is None  # automatic skills off for the subject
    conn.execute("""UPDATE workspace SET config = config || '{"auto_skills": true}' WHERE id = %s""", (ws,))
    assert repo.get_job(conn, library.schedule_skills(conn))["input"]["topic_id"] == str(other)


def _ctx(conn, jid):
    return JobContext(conn, repo.claim_next_job(conn, "w") if jid is None else _claim(conn, jid),
                      repo.get_workspace(conn, WS), RateLimitMonitor(repo.PgRateLimitStore(conn)))


def run_job(handler, conn, jid):
    """Run a job's handler and record its end, as the worker does."""
    status, reason = anyio.run(handler, _ctx(conn, jid))
    conn.execute("UPDATE research_job SET status = %s, status_reason = %s WHERE id = %s", (status, reason, jid))
    return status, reason


def _claim(conn, jid):
    conn.execute("UPDATE research_job SET run_after = now() - interval '1 second' WHERE id = %s", (jid,))
    job = repo.claim_next_job(conn, "w")
    assert job["id"] == jid
    return job


def test_skill_writer_from_a_page_goes_straight_to_its_test(conn, ws, monkeypatch):
    cl = make_claims(conn, ws, 6)
    tid = page(conn, ws, "Product structured data", cl)
    spec = {**SPEC, "decision": "create", "reuse_slug": "", "rationale": "a procedure", "slug": "",
            "inputs": "HTML", "outputs": "a list", "claim_version_ids": [str(cl[0]["claim_version_id"])],
            "test_cases": [{"name": "page case", "kind": "representative", "input": "<html>", "must_include": ["x"],
                            "must_not_include": [], "rubric": [], "critical": False}]}
    seen = {}

    async def fake_session(self, prompt, profile):
        seen["prompt"] = prompt
        if "write evaluation cases" in prompt:
            return _outcome(structured={"cases": [{"name": "blind case", "kind": "held_out", "input": "<p>",
                                                   "must_include": [], "must_not_include": [], "rubric": ["ok"],
                                                   "critical": False}]})
        return _outcome(structured=spec)

    monkeypatch.setattr(JobContext, "session", fake_session)
    jid = library.write_from_topic(conn, tid)
    assert library.write_from_topic(conn, tid) == jid  # one at a time per page
    status, _ = run_job(skill_jobs.skill_author, conn, jid)
    assert status == "completed" and 'wiki page "Product structured data"' in seen["prompt"]
    s = conn.execute("SELECT * FROM skill").fetchone()
    assert s["origin"] == "owner"  # you asked for it from the page
    assert conn.execute("SELECT topic_id FROM skill_topic WHERE skill_id = %s", (s["id"],)).fetchone()["topic_id"] == tid
    assert conn.execute("SELECT skill_check FROM topic WHERE id = %s", (tid,)).fetchone()["skill_check"]["outcome"] == "testing"
    nxt = conn.execute("SELECT id FROM research_job WHERE kind = 'eval_author' AND status = 'queued'").fetchone()
    status, _ = run_job(skill_jobs.eval_author, conn, nxt["id"])
    assert status == "completed"
    test = conn.execute("SELECT * FROM research_job WHERE kind = 'evaluation' AND status = 'queued'").fetchone()
    assert test and test["input"]["skill_id"] == str(s["id"])  # its test is next; nothing waits for approval
    assert not [i for i in inbox.list_open(conn, ws) if i["kind"] in ("skill_candidate", "evaluation")]
    assert library.for_topic(conn, tid)["writing"]["kind"] == "evaluation"

    # a page without a procedure in it remembers why it has no skill
    spec.update(decision="no_skill", rationale="these are loose facts")
    other = page(conn, ws, "Loose facts", cl[:3])
    status, reason = run_job(skill_jobs.skill_author, conn, library.write_from_topic(conn, other))
    assert status == "completed" and reason == "no skill: these are loose facts"
    check = conn.execute("SELECT skill_check FROM topic WHERE id = %s", (other,)).fetchone()["skill_check"]
    assert check["outcome"] == "none" and check["note"] == "these are loose facts"


def test_a_rewrite_with_nothing_left_retires_the_skill(conn, ws, monkeypatch):
    cl = make_claims(conn, ws, 1)
    r = live_skill(conn, ws, cl)

    async def no_session(self, prompt, profile):
        raise AssertionError("no session is needed when no claim is left")

    monkeypatch.setattr(JobContext, "session", no_session)
    knowledge.revise_claim(conn, cl[0]["claim_id"], statement="", rationale="retracted", withdraw=True)
    jid = conn.execute("SELECT id FROM research_job WHERE kind = 'skill_author'").fetchone()["id"]
    status, reason = run_job(skill_jobs.skill_author, conn, jid)
    assert status == "completed" and reason.startswith("retired")
    s = skills.get_skill(conn, r["skill_id"])
    assert s["retired_at"] and s["decisions"][0]["decided_by"] == "gate"


# --------------------------------------------------------------------------- API

@pytest.fixture
def client(conn, monkeypatch):
    monkeypatch.setenv("INTELLIGENCE_DSN", TEST_DSN)
    from intelligence.api import app

    with TestClient(app) as c:
        yield c


def test_library_api(client, conn):
    run_seed(conn)
    cl = make_claims(conn, WS, 6)
    tid = page(conn, WS, "Product structured data", cl)
    r = live_skill(conn, WS, cl[:1])
    sid = str(r["skill_id"])
    assert client.post(f"/api/skills/{sid}/favorite", json={"on": True}).json() == {"favorite": True}
    lib = client.get("/api/skills", params={"ws": WS, "q": "audit"}).json()
    assert lib["auto"] and lib["skills"][0]["favorite"] and lib["skills"][0]["pages"][0]["title"] == "Product structured data"
    assert client.get(f"/api/topics/{tid}").json()["skills"][0]["id"] == sid
    assert client.get(f"/api/skills/{sid}").json()["pages"][0]["id"] == str(tid)
    assert client.post(f"/api/topics/{tid}/skill").status_code == 200
    assert client.post(f"/api/skills/{sid}/retire", json={"reason": "never used"}).status_code == 200
    assert client.post(f"/api/skills/{sid}/apply", json={"task": "audit this"}).status_code == 409
    assert client.post(f"/api/skills/{sid}/restore").status_code == 200
    assert client.post(f"/api/skills/{sid}/apply", json={"task": "audit this"}).status_code == 200


def test_a_rewrite_becomes_a_new_version_that_goes_to_its_test(conn, ws, monkeypatch):
    cl = make_claims(conn, ws, 2)
    r = live_skill(conn, ws, cl)
    seen = {}

    async def fake_session(self, prompt, profile):
        seen["prompt"] = prompt
        return _outcome(structured={**SPEC, "name": "Another name", "decision": "create", "reuse_slug": "",
                                    "rationale": "updated", "slug": "", "inputs": "", "outputs": "",
                                    "instructions": "1. Check robots meta.\n2. Check the revised rule.",
                                    "claim_version_ids": [], "test_cases": []})

    monkeypatch.setattr(JobContext, "session", fake_session)
    knowledge.revise_claim(conn, cl[0]["claim_id"], statement="Revised wording", rationale="new docs")
    jid = conn.execute("SELECT id FROM research_job WHERE kind = 'skill_author'").fetchone()["id"]
    status, _ = run_job(skill_jobs.skill_author, conn, jid)
    assert status == "completed" and "REWRITING the existing skill" in seen["prompt"] and "Revised wording" in seen["prompt"]
    s = skills.get_skill(conn, r["skill_id"])
    v2 = s["versions"][0]
    assert s["name"] == "Product page audit" and v2["version"] == 2 and v2["status"] == "candidate"
    assert v2["parent_version_id"] == r["version_id"] and v2["motivated_by"]["rewrite"] is True
    assert s["active_version_id"] == r["version_id"]  # the version in use stays until the new one passes
    test = conn.execute("SELECT input FROM research_job WHERE kind = 'evaluation' AND status = 'queued'").fetchone()
    assert test["input"]["subject_id"] == str(v2["id"])
