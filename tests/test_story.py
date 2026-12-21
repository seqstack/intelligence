"""A run's story: each agent under its own name, when it waited, and what it found."""

import json

import pytest
from fastapi.testclient import TestClient

from intelligence.db import repo
from intelligence.runtime.events import RuntimeEvent
from intelligence.services import trail
from tests.conftest import TEST_DSN


@pytest.fixture
def client(conn, monkeypatch):
    monkeypatch.setenv("INTELLIGENCE_DSN", TEST_DSN)
    from intelligence.api import app

    with TestClient(app) as c:
        c.post("/api/seed")
        yield c


def play(conn, job, events):
    for seq, (at, typ, agent, data) in enumerate(events, start=1):
        repo.insert_event(conn, job, RuntimeEvent(type=typ, seq=seq, ts=1796800000 + at, job_id=str(job), agent=agent, data=data))


def spawn(tid, desc, task, kind="researcher"):
    return {"tool": "Agent", "tool_use_id": tid, "input": json.dumps(
        {"subagent_type": kind, "description": desc, "prompt": f"task_id: {task}\nObjective: look"})}


def fetch(tid, url):
    return {"tool": "WebFetch", "tool_use_id": tid, "input": json.dumps({"url": url, "prompt": "Quote it"})}


def bundle(conn, job, task, n):
    b = conn.execute("INSERT INTO finding_bundle (job_id, task_id, status, idempotency_key, payload, open_questions) "
                     "VALUES (%s, %s, 'completed', %s, '{}', %s) RETURNING id",
                     (job, task, task, ["How fast do esters drop?", f"What of {task}?"])).fetchone()["id"]
    for i in range(n):
        conn.execute("INSERT INTO finding (bundle_id, job_id, workspace_id, ordinal, statement, verification_status) "
                     "VALUES (%s, %s, 'wine-sensory-analysis', %s, 'x', 'pending')", (b, job, i))


def test_helpers_keep_their_names_waits_and_findings(client, conn):
    job = repo.enqueue_job(conn, "wine-sensory-analysis", "What happens after opening?")
    play(conn, job, [
        (0, "job.started", "main", {"profile": "research"}),
        (1, "agent.text", "main", {"text": "Plan: two parts, so two researchers.\nStarting."}),
        (2, "tool.started", "main", spawn("h1", "Esters", "job-1-r1")),
        (3, "tool.started", "main", spawn("h2", "Esters", "job-1-r2")),
        (4, "tool.started", "main", spawn("h3", "Push back", "job-1-c1", "challenger")),
        (5, "job.completed", "main", {"num_turns": 3}),
        (5, "job.waiting_for_workers", "main", {"active_tasks": ["a"]}),
        (6, "tool.started", "h1", fetch("f1", "https://www.mdpi.com/1/2")),
        (7, "tool.started", "h2", fetch("f2", "https://example.com/blog")),
        (8, "tool.completed", "h2", {"tool_use_id": "f2", "is_error": True, "preview": "404"}),
        (9, "agent.text", "h1", {"text": "I staged two claims."}),
        (10, "task.completed", "h1", {"status": "completed", "summary": "I staged two claims."}),
        (12, "task.completed", "h2", {"status": "completed", "summary": "Nothing found."}),
        (13, "job.started", "main", {"profile": "research"}),
    ])
    bundle(conn, job, "job-1-r1", 2)
    bundle(conn, job, "job-1-consolidated", 1)
    conn.execute("UPDATE research_job SET status = 'running' WHERE id = %s", (job,))
    s = trail.job_story(conn, job)
    lead, a, b, c = s["agents"]
    assert [x["name"] for x in s["agents"]] == ["Lead", "Esters", "Esters 2", "Push back"]
    assert [x["role"] for x in s["agents"]] == ["Researcher", "Researcher", "Researcher", "Challenger"]
    assert lead["waits"] == [[5.0, 13.0]] and lead["to"] is None and lead["findings"] == 1
    assert (a["from"], a["to"], a["findings"]) == (2.0, 10.0, 2) and c["to"] is None
    assert s["plans"] == [{"t": 1.0, "text": "two parts, so two researchers."}]
    assert s["counts"]["reads"] == 2 and s["counts"]["failed"] == 1 and s["counts"]["helpers"] == 3
    reads = [x for x in s["steps"] if x["kind"] == "read"]
    assert [(x["who"], x["group"]) for x in reads] == [("Esters", "paper"), ("Esters 2", "web")]
    # The lead's pause is not told as an ending, and its return is not told as someone taking over.
    assert [x["verb"] for x in s["steps"] if x["agent"] == "main"][-1] == "Waited"
    assert [x["text"] for x in s["steps"] if x["verb"] == "Finished"] == ["", "Nothing found."]
    # A stopped run leaves nobody working.
    conn.execute("UPDATE research_job SET status = 'cancelled' WHERE id = %s", (job,))
    assert trail.job_story(conn, job)["agents"][3]["status"] == "stopped"


def test_a_second_named_session_is_its_own_agent(client, conn):
    job = repo.enqueue_job(conn, "wine-sensory-analysis", "Write it", kind="topic_article")
    play(conn, job, [(0, "job.started", "main", {"profile": "topic_article"}), (4, "job.completed", "main", {}),
                     (5, "job.started", "main", {"profile": "lesson_check"}), (9, "job.completed", "main", {})])
    s = trail.job_story(conn, job)
    assert [(a["name"], a["from"], a["to"]) for a in s["agents"]] == [("Article writer", 0, 5), ("Fact checker", 5, 9)]


def test_a_retry_after_a_failure_continues_the_same_agent(client, conn):
    job = repo.enqueue_job(conn, "wine-sensory-analysis", "Again")
    play(conn, job, [(0, "job.started", "main", {"profile": "research"}), (1, "tool.started", "main", spawn("h1", "Esters", "t1")),
                     (2, "job.failed", "main", {"subtype": "error"}), (9, "job.started", "main", {"profile": "research"})])
    conn.execute("UPDATE research_job SET status = 'running' WHERE id = %s", (job,))
    s = trail.job_story(conn, job)
    assert [(a["name"], a["status"]) for a in s["agents"]] == [("Lead", "running"), ("Esters", "stopped")]
    assert s["steps"][-1]["verb"] == "Started again"


def test_source_groups():
    assert trail.source_group("link.springer.com") == "paper"
    assert trail.source_group("ucdavis.edu") == "official" and trail.source_group("ox.ac.uk") == "official"
    assert trail.source_group("decanter.com") == "web"
    assert trail.source_group("decanter.com", "peer_reviewed") == "paper"


def test_open_questions_leave_out_what_was_asked(client, conn):
    job = repo.enqueue_job(conn, "wine-sensory-analysis", "First")
    bundle(conn, job, "t1", 0)
    bundle(conn, job, "t2", 0)
    url = "/api/workspaces/wine-sensory-analysis/open-questions"
    assert sorted(q["text"] for q in client.get(url).json()) == ["How fast do esters drop?", "What of t1?", "What of t2?"]
    repo.enqueue_job(conn, "wine-sensory-analysis", "how fast do esters drop?")
    assert sorted(q["text"] for q in client.get(url).json()) == ["What of t1?", "What of t2?"]
    jobs = client.get("/api/workspaces/wine-sensory-analysis/jobs?kind=research,maintenance").json()
    assert len(jobs) == 2 and jobs[0]["held"] == 0 and jobs[0]["helpers"] == 0


def test_a_tool_step_says_what_came_back_and_how_long_it_took(client, conn):
    job = repo.enqueue_job(conn, "wine-sensory-analysis", "Sizes")
    play(conn, job, [
        (0, "job.started", "main", {"profile": "research"}),
        (2, "tool.started", "main", fetch("f1", "https://www.mdpi.com/1/2")),
        (5, "tool.completed", "main", {"tool_use_id": "f1", "is_error": False, "size": 41208}),
        (6, "tool.started", "main", {"tool": "WebSearch", "tool_use_id": "s1", "input": json.dumps({"query": "esters"})}),
    ])
    read, search = [x for x in trail.job_story(conn, job)["steps"] if x["kind"] in ("read", "search")]
    assert (read["tool"], read["size"], read["took"]) == ("WebFetch", 41208, 3.0)
    assert search["tool"] == "WebSearch" and "took" not in search  # still waiting for its result


def test_the_console_learns_what_came_back_and_who_was_never_started(client, conn):
    job = repo.enqueue_job(conn, "wine-sensory-analysis", "Heads")
    play(conn, job, [
        (0, "job.started", "main", {"profile": "research", "agents": ["general-purpose", "researcher", "challenger", "verifier"]}),
        (1, "tool.started", "main", spawn("h1", "Esters", "job-1-r1")),
        (2, "tool.started", "h1", fetch("f1", "https://www.mdpi.com/1/2")),
        (4, "tool.completed", "h1", {"tool_use_id": "f1", "is_error": False, "size": 900, "head": "Esters fade within days."}),
    ])
    s = trail.job_story(conn, job)
    assert s["available"] == ["Challenger", "Verifier"]
    assert [x["got"] for x in s["steps"] if x["kind"] == "read"] == ["Esters fade within days."]
