"""Claim flags: mark, re-check (stubbed verifier), and the owner's keep / revise / withdraw decisions."""

import anyio
import pytest

from intelligence.db import repo
from intelligence.jobs import HANDLERS
from intelligence.jobs.context import JobContext
from intelligence.runtime import RateLimitMonitor
from intelligence.services import GateError, flags, inbox, knowledge
from tests.test_services import _outcome, claims_from_job, ws  # noqa: F401  (fixture)


def _run_recheck(conn, ws, monkeypatch, verdict):
    prompts = []

    async def fake(self, prompt, profile):
        prompts.append((prompt, profile))
        return _outcome(structured={"verdict": verdict, "note": "Read the page again.",
                                    "suggested_statement": "Narrower statement." if verdict != "still_supported" else "",
                                    "sources_checked": [], "newer_sources": [],
                                    "retraction_or_withdrawal_found": False})

    monkeypatch.setattr(JobContext, "session", fake)
    conn.execute("UPDATE research_job SET status = 'completed' WHERE kind <> 'recheck'")
    job = repo.claim_next_job(conn, "w")
    assert job["kind"] == "recheck"
    ctx = JobContext(conn, job, repo.get_workspace(conn, ws), RateLimitMonitor(repo.PgRateLimitStore(conn)))
    status, reason = anyio.run(HANDLERS["recheck"], ctx)
    assert status == "completed" and verdict.replace("_", " ") in reason
    return prompts


def test_flag_recheck_and_revise(conn, ws, monkeypatch):
    _, claims = claims_from_job(conn, ws)
    cid = claims[0]["claim_id"]
    f = flags.create(conn, cid, "doubtful", note="I read it changed in 2025", quote="the sentence")
    assert f["status"] == "checking" and f["recheck"]["status"] == "queued"
    # Flagging again updates the one open flag and does not queue a second re-check.
    again = flags.create(conn, cid, "outdated")
    assert again["id"] == f["id"] and again["kind"] == "outdated"
    assert conn.execute("SELECT count(*) n FROM research_job WHERE kind = 'recheck'").fetchone()["n"] == 1
    assert flags.open_by_claim(conn, [str(cid)])[str(cid)]["label"] == "out of date"

    prompts = _run_recheck(conn, ws, monkeypatch, "narrower")
    prompt, profile = prompts[0]
    assert "I read it changed in 2025" in prompt and "out of date" in prompt and profile.name == "recheck"
    assert "WebFetch" in profile.tools
    f = flags.view(conn, flags.open_flag(conn, cid))
    assert f["status"] == "result_ready" and f["recheck"]["output"]["verdict"] == "narrower"
    assert any(i["kind"] == "claim_flag" for i in inbox.list_open(conn, ws))

    done = flags.resolve(conn, f["id"], "revise")  # takes the suggested statement
    assert done["resolution"] == "revised" and flags.open_flag(conn, cid) is None
    assert knowledge.current_version(conn, cid)["statement"] == "Narrower statement."
    assert not any(i["kind"] == "claim_flag" for i in inbox.list_open(conn, ws))
    with pytest.raises(GateError):
        flags.resolve(conn, f["id"], "keep")


def test_mark_only_keep_and_withdraw(conn, ws):
    _, claims = claims_from_job(conn, ws)
    a, b = claims[0]["claim_id"], claims[1]["claim_id"]
    f = flags.create(conn, a, "wrong", recheck=False)
    assert f["status"] == "open" and f["recheck"] is None
    kept = flags.resolve(conn, f["id"], "keep", note="Checked it myself")
    assert kept["resolution"] == "kept"
    dec = conn.execute("SELECT * FROM change_decision WHERE object_id = %s AND decision = 'no_change'", (a,)).fetchone()
    assert dec["rationale"] == "Checked it myself"

    g = flags.create(conn, b, "research_again", recheck=False)
    flags.resolve(conn, g["id"], "withdraw")
    assert knowledge.current_version(conn, b)["status"] == "withdrawn"
    with pytest.raises(GateError):
        flags.create(conn, b, "wrong")
    with pytest.raises(GateError):
        flags.create(conn, a, "nonsense")
