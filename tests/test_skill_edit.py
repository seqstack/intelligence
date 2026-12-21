"""Changing a skill: the owner edits it or asks Claude to change it; either way a new version is tested, its test
decides, and the owner can still use a version its test set aside. Tested without Claude sessions."""

import pytest

from intelligence.jobs import skills as skill_jobs
from intelligence.jobs.context import JobContext
from intelligence.services import GateError, skills
from tests.test_library import make_claims, run_job
from tests.test_library import ws  # noqa: F401  (fixture)
from tests.test_services import SPEC, _outcome


def _live(conn, ws, claims):
    """A skill in use, grounded in one claim."""
    r = skills.create_candidate(conn, ws, SPEC, claim_version_ids=[str(claims[0]["claim_version_id"])])
    skills.use_anyway(conn, r["version_id"], "set up for the test")
    return r


def test_an_edit_is_a_new_version_that_its_test_decides(conn, ws):
    cl = make_claims(conn, ws, 2)
    r = _live(conn, ws, cl)
    out = skills.edit(conn, r["skill_id"], {"instructions": SPEC["instructions"] + "\n4. Check price."})
    v2 = conn.execute("SELECT * FROM skill_version WHERE id = %s", (out["version_id"],)).fetchone()
    assert v2["version"] == 2 and v2["status"] == "candidate" and v2["parent_version_id"] == r["version_id"]
    assert v2["applicability"] == SPEC["applicability"] and v2["motivated_by"] == {"edit": "owner"}
    s = skills.get_skill(conn, r["skill_id"])
    assert s["active_version_id"] == r["version_id"]  # the version in use stays until the test decides
    assert [d["claim_version_id"] for d in s["versions"][0]["dependencies"]] == [cl[0]["claim_version_id"]]
    test = conn.execute("SELECT * FROM research_job WHERE id = %s", (out["test_job_id"],)).fetchone()
    assert test["kind"] == "evaluation" and test["input"]["subject_id"] == str(out["version_id"])
    with pytest.raises(GateError, match="nothing changed"):
        skills.edit(conn, r["skill_id"], {"instructions": SPEC["instructions"]})


def test_a_rename_alone_makes_no_version(conn, ws):
    r = _live(conn, ws, make_claims(conn, ws, 1))
    assert skills.edit(conn, r["skill_id"], {}, name="  Product page check ")["renamed"]
    s = skills.get_skill(conn, r["skill_id"])
    assert s["name"] == "Product page check" and len(s["versions"]) == 1


def test_the_owner_can_use_a_version_its_test_set_aside(conn, ws):
    r = _live(conn, ws, make_claims(conn, ws, 1))
    v2 = skills.edit(conn, r["skill_id"], {"description": "Audit a product page, quickly."})["version_id"]
    conn.execute("UPDATE skill_version SET status = 'rejected' WHERE id = %s", (v2,))
    skills.use_anyway(conn, v2, "I prefer the shorter description")
    s = skills.get_skill(conn, r["skill_id"])
    assert s["active_version_id"] == v2 and s["versions"][0]["status"] == "approved"
    assert s["decisions"][0]["decided_by"] == "owner" and "shorter" in s["decisions"][0]["rationale"]
    with pytest.raises(GateError):
        skills.use_anyway(conn, v2)


def test_claude_changes_a_skill_as_the_owner_asked(conn, ws, monkeypatch):
    cl = make_claims(conn, ws, 2)
    r = _live(conn, ws, cl)
    seen = {}

    async def fake_session(self, prompt, profile):
        seen["prompt"] = prompt
        return _outcome(structured={**SPEC, "decision": "create", "reuse_slug": "", "rationale": "added the step",
                                    "slug": "", "inputs": "", "outputs": "", "name": "Ignored",
                                    "instructions": SPEC["instructions"] + "\n4. Check the price markup.",
                                    "claim_version_ids": [], "test_cases": []})

    monkeypatch.setattr(JobContext, "session", fake_session)
    jid = skills.ask_change(conn, r["skill_id"], "Add a step that checks the price markup")
    assert skills.get_skill(conn, r["skill_id"])["changing"][0]["owner_change"].startswith("Add a step")
    status, _ = run_job(skill_jobs.skill_author, conn, jid)
    assert status == "completed" and "CHANGING the existing skill" in seen["prompt"]
    assert "<change>Add a step that checks the price markup</change>" in seen["prompt"]
    s = skills.get_skill(conn, r["skill_id"])
    assert s["name"] == SPEC["name"] and s["versions"][0]["version"] == 2 and s["versions"][0]["status"] == "candidate"
    assert conn.execute("SELECT 1 FROM research_job WHERE kind = 'evaluation' AND input->>'subject_id' = %s",
                        (str(s["versions"][0]["id"]),)).fetchone()  # tested like any other version
    with pytest.raises(GateError):
        skills.ask_change(conn, r["skill_id"], "no")
