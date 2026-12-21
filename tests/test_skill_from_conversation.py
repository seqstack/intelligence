"""Make this a skill: a conversation's procedure becomes a skill, and its facts go into the encyclopedia first.
The Claude API and the skill writer's session are stubbed."""

import anyio
import pytest

from intelligence.db import repo
from intelligence.jobs import ask_api, converse
from intelligence.jobs import skills as skill_jobs
from intelligence.jobs.context import Interrupted, JobContext
from intelligence.services import knowledge, skills
from tests.test_conversations import _json, _resp, _thread, api_key  # noqa: F401  (fixture)
from tests.test_library import _ctx, run_job
from tests.test_services import SPEC, _outcome, ws  # noqa: F401  (fixture)

FROM_CHAT = {
    "has_procedure": True, "why_not": "", "name": "Plan a grower Champagne tasting",
    "request": "Plans a grower Champagne tasting for a club: flights, order and pours.",
    "steps_md": "1. Ask how many people and bottles.\n2. Group the wines into flights of two.\n3. Serve blanc de "
                "blancs before pinot-led wines.",
    "use_when": "Planning a tasting of grower Champagne.", "not_when": "Large commercial events.",
    "inputs": "Number of guests, budget, wines on hand.", "outputs": "Flights, order and pour sizes.",
    "facts": [{"statement": "Pierre Moncuit uses no reserve wines, even in its non-vintage Champagnes.",
               "about": "Pierre Moncuit"},
              {"statement": "A 75 cl bottle gives about sixteen 45 ml tasting pours.", "about": "pours"}],
    "judgements": [{"text": "Always serve the lightest wines first.", "reason": "they get lost after big ones"}],
}


def _make(conn, ws, monkeypatch, out=FROM_CHAT):
    a = _thread(conn, ws, monkeypatch)

    async def create(**kw):
        assert "<conversation>" in kw["messages"][0]["content"]
        return _resp([_json(out)])
    monkeypatch.setattr(ask_api, "_create", create)
    return a, anyio.run(lambda: converse.make_skill(conn, a["thread_id"], "medium"))


def test_a_conversation_becomes_a_skill_after_its_facts_are_checked_into_the_wiki(conn, ws, api_key, monkeypatch):
    a, out = _make(conn, ws, monkeypatch)
    check = repo.get_job(conn, out["check_job_id"])
    assert check["kind"] == "research" and check["input"]["purpose"] == "check_facts" and check["input"]["for_skill"]
    assert "1. Pierre Moncuit uses no reserve wines" in check["prompt"] and "2. A 75 cl bottle" in check["prompt"]
    job = repo.get_job(conn, out["skill_job_id"])
    assert job["kind"] == "skill_author" and job["input"]["wait_for"] == [str(check["id"])]
    note = conn.execute("SELECT * FROM owner_note WHERE thread_id = %s", (a["thread_id"],)).fetchone()
    assert note["kind"] == "judgement" and note["text"] == "Always serve the lightest wines first."

    # The writer waits while the facts are being checked, without using up an attempt.
    with pytest.raises(Interrupted) as waiting:
        anyio.run(skill_jobs.skill_author, _ctx(conn, job["id"]))
    assert waiting.value.status == "queued" and "checked" in waiting.value.reason
    assert repo.get_job(conn, job["id"])["attempts"] == 0
    conn.execute("UPDATE research_job SET status = 'queued', locked_by = NULL WHERE id = %s", (job["id"],))  # as the worker does

    # The check confirms one fact (it becomes a claim in the wiki) and can't confirm the other.
    repo.stage_bundle(conn, check["id"], check["workspace_id"], {"task_id": "t-check", "status": "completed", "findings": [
        {"statement": FROM_CHAT["facts"][0]["statement"], "verification_status": "pending",
         "evidence": [{"url": "https://champagne.example/moncuit", "locator": "Range", "relation": "supports"}]},
        {"statement": FROM_CHAT["facts"][1]["statement"], "verification_status": "pending",
         "evidence": [{"url": "https://blog.example/pours", "locator": "Pours", "relation": "supports"}]}]})
    good, bad = conn.execute("SELECT id FROM finding WHERE job_id = %s ORDER BY ordinal", (check["id"],)).fetchall()
    claim = knowledge.accept_finding(conn, good["id"])
    knowledge.reject_finding(conn, bad["id"], note="no source backs it")
    conn.execute("UPDATE research_job SET status = 'published' WHERE id = %s", (check["id"],))

    seen = {}

    async def fake_session(self, prompt, profile):
        seen["prompt"] = prompt
        return _outcome(structured={**SPEC, "decision": "create", "reuse_slug": "", "rationale": "", "slug": "",
                                    "name": "Plan a grower Champagne tasting", "test_cases": [],
                                    "claim_version_ids": [str(claim["claim_version_id"])],
                                    "unbacked": [FROM_CHAT["facts"][1]["statement"]]})
    monkeypatch.setattr(JobContext, "session", fake_session)
    status, _ = run_job(skill_jobs.skill_author, conn, job["id"])
    assert status == "completed"
    assert "comes from a conversation" in seen["prompt"] and "3. Serve blanc de blancs" in seen["prompt"]
    assert "- Always serve the lightest wines first." in seen["prompt"]
    assert f"- {claim['claim_version_id']}: Pierre Moncuit uses no reserve wines" in seen["prompt"]

    sid = conn.execute("SELECT id FROM skill WHERE name = 'Plan a grower Champagne tasting'").fetchone()["id"]
    s = skills.get_skill(conn, sid)
    v = s["versions"][0]
    assert v["motivated_by"]["from_thread"] == str(a["thread_id"])
    assert v["motivated_by"]["unconfirmed"] == [FROM_CHAT["facts"][1]["statement"]]
    assert [d["claim_version_id"] for d in v["dependencies"]] == [claim["claim_version_id"]]  # rests on the wiki


def test_a_conversation_without_a_procedure_makes_no_skill(conn, ws, api_key, monkeypatch):
    _, out = _make(conn, ws, monkeypatch, {**FROM_CHAT, "has_procedure": False, "steps_md": "",
                                           "why_not": "It explained Champagne styles but worked out nothing to do."})
    assert out["skill_job_id"] is None and out["why_not"].startswith("It explained")
    assert conn.execute("SELECT count(*) n FROM research_job WHERE kind IN ('skill_author', 'research') "
                        "AND input->>'for_skill' IS NOT NULL").fetchone()["n"] == 0


def test_a_procedure_without_facts_is_written_at_once(conn, ws, api_key, monkeypatch):
    _, out = _make(conn, ws, monkeypatch, {**FROM_CHAT, "facts": []})
    assert out["check_job_id"] is None
    assert repo.get_job(conn, out["skill_job_id"])["input"]["wait_for"] == []
