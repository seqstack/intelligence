"""Home and ask: retrieval, the no-match path, a stubbed answer, and the home/search endpoints."""

import anyio
import pytest
from fastapi.testclient import TestClient

from intelligence.db import repo
from intelligence.jobs import ask as ask_mod
from intelligence.jobs.context import JobContext
from intelligence.services import GateError
from tests.conftest import TEST_DSN
from tests.test_services import _outcome, claims_from_job, ws  # noqa: F401  (fixture)


def test_terms_drop_stopwords():
    assert ask_mod.terms("Does a merchant listing need a price above zero?") == [
        "merchant", "listing", "price", "above", "zero"]
    assert ask_mod.terms("is it?") == []


def test_retrieve_prefers_matching_claims_in_one_workspace(conn, ws):
    claims_from_job(conn, ws)
    got_ws, claims = ask_mod.retrieve(conn, "Which robots directive excludes a product page from the index?")
    assert got_ws == ws and "noindex" in claims[0]["statement"]
    assert ask_mod.retrieve(conn, "tannin structure of old vines")[1] == []


def test_answer_without_matches_runs_no_session(conn, ws, monkeypatch):
    async def boom(self, prompt, profile):
        raise AssertionError("no session expected")

    monkeypatch.setattr(JobContext, "session", boom)
    a = anyio.run(ask_mod.answer, conn, "tannin structure of old vines")
    assert a["answerable"] == "no" and a["research_prompt"] and a["thread_id"]
    job = conn.execute("SELECT * FROM research_job WHERE id = %s", (a["job_id"],)).fetchone()
    assert job["attempts"] == 0 and job["thread_id"] == a["thread_id"]  # recorded, no session
    with pytest.raises(GateError):
        anyio.run(ask_mod.answer, conn, "hi")


def test_answer_cites_claims_and_records_job(conn, ws, monkeypatch):
    claims_from_job(conn, ws)

    async def fake(self, prompt, profile):
        assert "[1]" in prompt and profile.name == "ask"
        return _outcome(structured={"answerable": "yes", "answer_md": "Yes. Noindex removes it [1]. Bogus [9].",
                                    "cited": [1, 9], "research_prompt": "q"})

    monkeypatch.setattr(JobContext, "session", fake)
    a = anyio.run(ask_mod.answer, conn, "Does a robots noindex directive exclude a product page?")
    assert a["answerable"] == "yes" and "[9]" not in a["answer_md"]
    assert [c["n"] for c in a["citations"]] == [1] and a["workspace_name"]
    job = conn.execute("SELECT * FROM research_job WHERE id = %s", (a["job_id"],)).fetchone()
    assert job["kind"] == "ask" and job["status"] == "completed" and job["finished_at"]


def test_follow_up_keeps_thread_workspace_history_and_cited_claims(conn, ws, monkeypatch):
    claims_from_job(conn, ws)
    prompts = []

    async def fake(self, prompt, profile):
        prompts.append(prompt)
        return _outcome(structured={"answerable": "yes", "answer_md": "Yes. Noindex removes it [1].",
                                    "cited": [1], "research_prompt": "q", "read_as": "Does noindex remove it?",
                                    "follow_ups": ["What about canonical tags?", "  "]})

    monkeypatch.setattr(JobContext, "session", fake)
    first = anyio.run(ask_mod.answer, conn, "Does a robots noindex directive exclude a product page?")
    cited = first["citations"][0]["claim_id"]
    assert first["follow_ups"] == ["What about canonical tags?"] and first["read_as"]
    # A vague follow-up matches nothing on its own; the thread carries its claims and history.
    second = anyio.run(ask_mod.answer, conn, "and why would that be?", None, first["thread_id"])
    assert second["thread_id"] == first["thread_id"] and second["workspace_id"] == first["workspace_id"]
    assert "Conversation so far" in prompts[1] and "Owner asked: Does a robots" in prompts[1]
    job = conn.execute("SELECT input FROM research_job WHERE id = %s", (second["job_id"],)).fetchone()
    assert cited in [c["claim_id"] for c in job["input"]["claims"]]
    t = ask_mod.get_thread(conn, first["thread_id"])
    assert [x["question"] for x in t["turns"]] == [first["question"], second["question"]]
    assert ask_mod.list_threads(conn)[0]["turns"] == 2
    ask_mod.delete_thread(conn, first["thread_id"])
    assert ask_mod.get_thread(conn, first["thread_id"]) is None
    with pytest.raises(GateError):
        anyio.run(ask_mod.answer, conn, "one more question", None, first["thread_id"])


def test_home_and_global_search(conn, monkeypatch):
    monkeypatch.setenv("INTELLIGENCE_DSN", TEST_DSN)
    from intelligence.api import app

    with TestClient(app) as client:
        client.post("/api/seed")
        claims_from_job(conn, "ecommerce-seo")
        h = client.get("/api/home").json()
        tiles = {w["id"]: w for w in h["workspaces"]}
        assert tiles["ecommerce-seo"]["stats"].startswith("2 claims")
        assert tiles["wine-sensory-analysis"]["cta"] == "Start research"
        assert any(d["kind"] == "consent" for d in h["decisions"])
        assert set(h["week"]) == {"research", "claims", "skills_live", "memories", "reflections"}
        found = client.get("/api/search?q=noindex").json()
        assert found and found[0]["workspace_id"] == "ecommerce-seo"


def test_an_answer_knows_its_gap_was_researched(conn, ws, monkeypatch):
    """The box under an old answer follows the research it led to, instead of offering the same research again."""
    claims_from_job(conn, ws)
    gap = "How fast does a noindex directive remove a product page from the index, and does crawl rate change it?"

    async def fake(self, prompt, profile):
        return _outcome(structured={"answerable": "partly", "answer_md": "Noindex removes it [1].", "cited": [1],
                                    "research_prompt": gap})

    monkeypatch.setattr(JobContext, "session", fake)
    before = repo.enqueue_job(conn, ws, gap)  # research from before the answer did not fill its gap
    conn.execute("UPDATE research_job SET created_at = now() - interval '1 day' WHERE id = %s", (before,))
    a = anyio.run(ask_mod.answer, conn, "Does a robots noindex directive exclude a product page?")
    # One test is one transaction, where now() stands still: the answer came a moment earlier.
    conn.execute("UPDATE research_job SET created_at = now() - interval '1 hour' WHERE id = %s", (a["job_id"],))
    look = lambda: ask_mod.get_thread(conn, a["thread_id"])["turns"][0]["researched"]  # noqa: E731
    assert look() is None
    repo.enqueue_job(conn, ws, "Which wines age best in oak?")
    assert look() is None
    near = repo.enqueue_job(conn, ws, gap.replace("How fast does", "How quickly does").replace("change it", "matter"))
    assert (look()["id"], look()["same"]) == (near, False)
    same = repo.enqueue_job(conn, ws, gap + "\n")
    assert (look()["id"], look()["same"], look()["status"], look()["claims"]) == (same, True, "queued", 0)
    conn.execute("UPDATE research_job SET status = 'failed' WHERE id = %s", (same,))
    assert look()["id"] == near  # research that failed filled nothing
    conn.execute("UPDATE research_job SET status = 'cancelled' WHERE id = %s", (near,))
    assert look() is None
