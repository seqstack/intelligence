"""The independent check: verdicts are kept one by one, and an early end never strands the run."""

import json

import pytest

from intelligence.db import repo
from intelligence.jobs import research as rj
from intelligence.jobs.context import Interrupted, JobContext
from intelligence.mcp_tools import tool_name
from intelligence.services import inbox, knowledge, sources, trail
from tests.test_autopublish import _finding, _job_with_findings
from tests.test_services import _outcome, ws  # noqa: F401  (fixture)
from tests.test_story import client, play  # noqa: F401  (fixture)
from tests.test_wiki import _ctx, _run


def verdict(fid, v="supported", **kw):
    return {"finding_id": str(fid), "verdict": v, "note": "", "corrected_statement": "", "source_types": [],
            "retraction_or_withdrawal_found": False, **kw}


@pytest.fixture
def recorder(monkeypatch):
    """Catch the function behind record_verdict, so a fake session can call it like the agent would."""
    seen = {}
    monkeypatch.setattr(rj, "make_verdict_server", lambda record: seen.setdefault("all", []).append(record) or {"record": record})
    return seen


def _start(conn, ws, n=3):
    job, ids = _job_with_findings(conn, ws, [(f"Statement number {i} about topic {i * 7}.", None, True) for i in range(n)])
    repo.update_job(conn, job, status="verifying")
    return job, ids


def test_each_verdict_is_saved_as_it_is_given(conn, ws, monkeypatch, recorder):
    job, ids = _start(conn, ws)
    url = _url(conn, ids[0])

    async def fake(self, prompt, profile):
        assert tool_name("record_verdict") in profile.allowed_tools
        batch = conn.execute("SELECT data FROM job_event WHERE type = 'check.batch'").fetchone()["data"]
        assert batch["findings"] == [str(i) for i in ids]
        record = recorder["all"][-1]
        assert record(verdict("nope")).startswith("unknown finding_id")
        assert "corrected_statement" in record(verdict(ids[0], "partially_supported"))
        assert _finding(conn, ids[0])["verification"] is None
        assert record(verdict(ids[0], source_types=[{"url": url, "source_type": "peer_reviewed", "title": " A  real title "}])) is None
        assert _finding(conn, ids[0])["verification"]["verdict"] == "supported"  # before the session ends
        record(verdict(ids[1], "contradicted"))
        # The rest arrives in the final output; a verdict already recorded is not replaced by it.
        return _outcome(structured={"verdicts": [verdict(ids[2]), verdict(ids[1], "supported")]})

    monkeypatch.setattr(JobContext, "session", fake)
    assert _run(rj.verification, _ctx(conn, ws, "verification", {"parent_job_id": str(job)}))[0] == "completed"
    assert [_finding(conn, i)["verification"]["verdict"] for i in ids] == ["supported", "contradicted", "supported"]
    assert "published 2, not published 1" in repo.get_job(conn, job)["status_reason"]
    assert sources.titles(conn, ws)[sources.work_key(url)] == "A real title"


def _url(conn, fid):
    return conn.execute("SELECT s.url FROM finding_evidence e JOIN source s ON s.id = e.source_id WHERE finding_id = %s "
                        "LIMIT 1", (fid,)).fetchone()["url"]


@pytest.mark.parametrize(("status", "words"), [("cancelled", "was stopped"), ("failed", "failed")])
def test_a_check_that_ends_early_hands_over_without_publishing(conn, ws, monkeypatch, recorder, status, words):
    job, ids = _start(conn, ws)

    async def fake(self, prompt, profile):
        recorder["all"][-1](verdict(ids[0]))
        raise Interrupted(status, "x")

    monkeypatch.setattr(JobContext, "session", fake)
    with pytest.raises(Interrupted):
        _run(rj.verification, _ctx(conn, ws, "verification", {"parent_job_id": str(job)}))
    parent = repo.get_job(conn, job)
    assert parent["status"] == "review_ready" and parent["status_reason"] == f"the check {words} after 1 of 3 findings"
    assert {_finding(conn, i)["review_status"] for i in ids} == {"staged"}
    assert [i for i in inbox.list_open(conn, ws) if i["kind"] == "findings"]


def test_a_paused_check_keeps_the_run_waiting_and_resumes_where_it_was(conn, ws, monkeypatch, recorder):
    job, ids = _start(conn, ws)
    prompts = []

    async def fake(self, prompt, profile):
        prompts.append(prompt)
        if len(prompts) == 1:
            recorder["all"][-1](verdict(ids[0]))
            raise Interrupted("paused", "rate limit")
        return _outcome(structured={"verdicts": [verdict(ids[1]), verdict(ids[2])]})

    monkeypatch.setattr(JobContext, "session", fake)
    ctx = _ctx(conn, ws, "verification", {"parent_job_id": str(job)})
    with pytest.raises(Interrupted):
        _run(rj.verification, ctx)
    assert repo.get_job(conn, job)["status"] == "verifying"
    _run(rj.verification, ctx)
    assert str(ids[0]) not in prompts[1] and "verified 3 findings" in repo.get_job(conn, job)["status_reason"]


def test_stopping_a_check_that_has_not_started(conn, ws):
    job, _ = _start(conn, ws)
    check = repo.enqueue_job(conn, ws, "Verify", kind="verification", parent_job_id=job, input={"parent_job_id": str(job)})
    assert repo.request_cancel(conn, check) == "cancelled"
    assert repo.get_job(conn, job)["status"] == "review_ready"


def test_checking_the_rest_joins_a_check_that_is_under_way(client, conn):
    w = "wine-sensory-analysis"
    job, _ = _start(conn, w)
    repo.update_job(conn, job, status="review_ready")
    a = client.post(f"/api/jobs/{job}/verify").json()["id"]
    assert client.post(f"/api/jobs/{job}/verify").json()["id"] == a
    j = client.get(f"/api/jobs/{job}").json()
    assert j["status"] == "verifying" and [c["id"] for c in j["checks"]] == [a]
    assert j["findings"][0]["evidence"][0]["key"]


def test_the_story_of_a_check_names_the_findings(client, conn):
    w = "wine-sensory-analysis"
    job, ids = _start(conn, w)
    check = repo.enqueue_job(conn, w, "Verify", kind="verification", parent_job_id=job, input={"parent_job_id": str(job)})
    long = json.dumps(verdict(ids[0], "partially_supported", note="x" * 600))[:400] + "…(+300 chars)"
    play(conn, check, [
        (0, "check.batch", "main", {"findings": [str(ids[0])]}),
        (0, "job.started", "main", {"profile": "verification"}),
        (1, "tool.started", "main", {"tool": "WebFetch", "tool_use_id": "a", "input": json.dumps({"url": "https://ar5iv.labs.arxiv.org/html/1801.06857", "prompt": "Title"})}),
        (2, "tool.started", "main", {"tool": tool_name("record_verdict"), "tool_use_id": "b", "input": long})])
    story = trail.job_story(conn, check)
    assert [a["name"] for a in story["agents"]] == ["Verifier"]
    batch, read, v = story["steps"]
    assert (batch["kind"], batch["findings"], batch["text"]) == ("batch", [str(ids[0])], "1 finding")
    assert (read["key"], read["title"]) == ("arxiv:1801.06857", "arXiv paper 1801.06857")
    assert (v["finding"], v["verdict"], v["verb"]) == (str(ids[0]), "partially_supported", "Held in narrower wording")
    assert v["text"].startswith("Statement number 0")


def test_versions_of_a_paper_are_one_work():
    k = sources.work_key
    assert {k(u) for u in ("https://arxiv.org/abs/1801.06857", "https://arxiv.org/pdf/1801.06857v2.pdf", "http://www.arxiv.org/html/1801.06857v1",
                           "https://ar5iv.labs.arxiv.org/html/1801.06857", "https://doi.org/10.48550/arXiv.1801.06857")} == {"arxiv:1801.06857"}
    assert k("https://arxiv.org/abs/quant-ph/0105127") == k("https://ar5iv.labs.arxiv.org/html/quant-ph/0105127") == "arxiv:quant-ph/0105127"
    assert k("https://pmc.ncbi.nlm.nih.gov/articles/PMC123/") == k("https://www.ncbi.nlm.nih.gov/pmc/articles/PMC123/pdf/x.pdf") == "pmc:123"
    assert k("https://onlinelibrary.wiley.com/doi/full/10.1002/jsfa.1") == k("https://doi.org/10.1002/JSFA.1") == "doi:10.1002/jsfa.1"
    assert k("https://www.decanter.com/a/") == k("https://decanter.com/a") != k("https://decanter.com/b")
    assert sources.clean_title("https://x.org") is None and sources.clean_title("") is None

