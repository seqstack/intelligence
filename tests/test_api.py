"""API smoke test (TestClient against intelligence_test)."""

import pytest
from fastapi.testclient import TestClient

from tests.conftest import TEST_DSN
from tests.test_services import ws  # noqa: F401  (fixture)


@pytest.fixture
def client(conn, monkeypatch):
    monkeypatch.setenv("INTELLIGENCE_DSN", TEST_DSN)
    from intelligence.api import app

    with TestClient(app) as c:
        yield c


def test_end_to_end_review_flow(client):
    assert client.post("/api/seed").status_code == 200
    ws = client.get("/api/workspaces").json()
    assert [w["id"] for w in ws][:1] == ["ecommerce-seo"]
    detail = client.get("/api/workspaces/wine-sensory-analysis").json()
    ctx = detail["seed_context"][0]
    assert ctx["consent"] == "pending"
    client.post(f"/api/seed-context/{ctx['id']}/consent", json={"grant": True})
    assert client.get("/api/workspaces/wine-sensory-analysis/memories").json()[0]["provenance"] == "user_reported"

    jid = client.post("/api/workspaces/ecommerce-seo/jobs", json={"prompt": "What blocks indexing?"}).json()["id"]
    job = client.get(f"/api/jobs/{jid}").json()
    assert job["status"] == "queued" and job["findings"] == []
    assert client.post(f"/api/jobs/{jid}/cancel").json()["status"] == "cancelled"
    assert client.post(f"/api/jobs/{jid}/retry").status_code == 200

    sk = client.post("/api/workspaces/ecommerce-seo/skills/author", json={"request": "audit product pages"})
    assert sk.status_code == 200
    jobs = client.get("/api/workspaces/ecommerce-seo/jobs").json()
    assert {j["kind"] for j in jobs} == {"research", "skill_author"}

    r = client.post("/api/skill-versions/00000000-0000-0000-0000-000000000000/review",
                    json={"decision": "approve", "rationale": "x"})
    assert r.status_code == 409
    status = client.get("/api/status").json()
    assert "rate_limits" in status and status["blocked_until"] is None
    assert client.get("/api/workspaces/ecommerce-seo/graph").status_code == 200
    assert client.get("/api/workspaces/ecommerce-seo/search", params={"q": "index"}).json()
    assert client.get("/api/inbox").status_code == 200
    w = client.post("/api/workspaces/ecommerce-seo/watches", json={"query": "product snippets"}).json()
    assert client.get("/api/workspaces/ecommerce-seo/watches").json()[0]["enabled"] is False
    assert client.patch(f"/api/watches/{w['id']}", json={"cadence_days": 7}).json()["cadence_days"] == 7


def test_events_stream_ends_for_terminal_job(client):
    client.post("/api/seed")
    jid = client.post("/api/workspaces/ecommerce-seo/jobs", json={"prompt": "abc def"}).json()["id"]
    client.post(f"/api/jobs/{jid}/cancel")
    with client.stream("GET", f"/api/jobs/{jid}/stream") as s:
        body = "".join(s.iter_text())
    assert "event: status" in body and "cancelled" in body


def test_events_stream_delivers_events_live(client, conn):
    """A running job's stream must keep delivering events after the first notification (no lock deadlock)."""
    import asyncio
    import json

    from intelligence.api import job_stream

    client.post("/api/seed")
    jid = client.post("/api/workspaces/ecommerce-seo/jobs", json={"prompt": "abc def"}).json()["id"]
    conn.execute("UPDATE research_job SET status = 'running' WHERE id = %s", (jid,))
    conn.commit()

    def add_event(seq: int) -> None:
        conn.execute("INSERT INTO job_event (job_id, seq, ts, type, agent, data) "
                     "VALUES (%s, %s, now(), 'agent.text', 'main', %s)", (jid, seq, json.dumps({"text": f"e{seq}"})))
        conn.commit()

    async def run() -> list[str]:
        it = (await job_stream(jid)).body_iterator
        got = [await asyncio.wait_for(anext(it), 5)]          # initial status
        for seq in (1, 2, 3):                                   # each event must arrive promptly, not on reload
            await asyncio.to_thread(add_event, seq)
            chunk = await asyncio.wait_for(anext(it), 5)
            while '"seq": ' + str(seq) not in chunk:
                chunk = await asyncio.wait_for(anext(it), 5)
            got.append(chunk)
        await asyncio.to_thread(lambda: (conn.execute("UPDATE research_job SET status = 'completed' WHERE id = %s",
                                                      (jid,)), add_event(4)))
        async for chunk in it:                                   # ends once the job is terminal
            got.append(chunk)
        return got

    chunks = asyncio.run(asyncio.wait_for(run(), 30))
    body = "".join(chunks)
    assert all(f'"text": "e{n}"' in body for n in (1, 2, 3, 4)), body
    assert body.rstrip().endswith("}") and '"completed"' in body


def test_worker_endpoint_orders_queue_and_estimates_start(client, conn):
    client.post("/api/seed")
    ids = [client.post("/api/workspaces/ecommerce-seo/jobs", json={"prompt": f"question {i}"}).json()["id"]
           for i in range(3)]
    conn.execute("UPDATE research_job SET status = 'running', started_at = now() - interval '10 seconds' "
                 "WHERE id = %s", (ids[0],))
    conn.execute("UPDATE research_job SET run_after = now() + interval '5 minutes' WHERE id = %s", (ids[2],))
    conn.execute("INSERT INTO worker_heartbeat (worker_id, seen_at) VALUES ('w1', now())")
    conn.commit()
    d = client.get("/api/worker").json()
    assert [j["id"] for j in d["current"]] == [ids[0]]
    assert [j["id"] for j in d["queue"]] == [ids[1]] and [j["id"] for j in d["scheduled"]] == [ids[2]]
    assert d["queue"][0]["eta_s"] > 0  # waits for the running job
    assert d["scheduled"][0]["eta_s"] >= 290


def test_agents_lists_runs_not_the_queue_and_running_ones_first(client, conn):
    client.post("/api/seed")
    ids = [client.post("/api/workspaces/ecommerce-seo/jobs", json={"prompt": f"question {i}"}).json()["id"]
           for i in range(3)]
    conn.execute("UPDATE research_job SET status = 'running', started_at = now() - interval '20 minutes' "
                 "WHERE id = %s", (ids[0],))
    conn.execute("UPDATE research_job SET status = 'completed', started_at = now() - interval '1 minute', "
                 "finished_at = now() WHERE id = %s", (ids[1],))
    conn.commit()
    d = client.get("/api/agents").json()
    assert [r["id"] for r in d["runs"]] == [ids[0], ids[1]]  # ids[2] waits in "Up next"
    assert d["total"] == 2


def test_trying_again_twice_queues_one_run_and_clears_the_failure(client, conn):
    from intelligence.services import inbox
    client.post("/api/seed")
    jid = client.post("/api/workspaces/ecommerce-seo/jobs", json={"prompt": "a question"}).json()["id"]
    conn.execute("UPDATE research_job SET status = 'failed' WHERE id = %s", (jid,))
    inbox.add(conn, "ecommerce-seo", "job_failed", "research_job", jid, "research failed: a question")
    conn.commit()
    a = client.post(f"/api/jobs/{jid}/retry").json()
    b = client.post(f"/api/jobs/{jid}/retry").json()
    assert a["id"] == b["id"] and b["existing"]
    assert not [i for i in client.get("/api/inbox").json() if i["kind"] == "job_failed"]
    assert client.get(f"/api/jobs/{jid}").json()["retry"] == {"id": a["id"], "status": "queued"}
    late = conn.execute("INSERT INTO research_job (workspace_id, title, prompt, status, kind, parent_job_id) "
                        "SELECT workspace_id, title, prompt, 'cancelled', kind, id FROM research_job WHERE id = %s "
                        "RETURNING id", (jid,)).fetchone()["id"]
    conn.commit()
    assert late and client.get(f"/api/jobs/{jid}").json()["retry"]["id"] == a["id"]  # the one still on its way


def test_a_stopping_worker_hands_its_jobs_back(conn, ws):
    from intelligence.db import repo
    a = repo.enqueue_job(conn, ws, "one")
    b = repo.enqueue_job(conn, ws, "two")
    for j in (a, b):
        conn.execute("UPDATE research_job SET status = 'running', locked_by = 'Mac:1', attempts = 1 WHERE id = %s", (j,))
    conn.execute("UPDATE research_job SET status = 'cancel_requested' WHERE id = %s", (b,))
    assert repo.release_worker_jobs(conn, "Mac:1") == 2
    ja, jb = repo.get_job(conn, a), repo.get_job(conn, b)
    assert (ja["status"], ja["locked_by"], ja["attempts"]) == ("queued", None, 0)
    assert jb["status"] == "cancelled" and jb["finished_at"] is not None


def test_trail_story_agents_flags_and_not_found(client, conn):
    from intelligence.db import repo
    from intelligence.runtime.events import RuntimeEvent
    from tests.test_services import claims_from_job

    client.post("/api/seed")
    job, claims = claims_from_job(conn, "ecommerce-seo")
    cid = str(claims[0]["claim_id"])
    for seq, (typ, agent, data) in enumerate([
            ("job.started", "main", {"model": "m", "profile": "research"}),
            ("tool.started", "main", {"tool": "WebSearch", "input": '{"query": "noindex product page"}', "tool_use_id": "t1"}),
            ("tool.started", "main", {"tool": "WebFetch", "input": '{"url": "https://developers.google.com/search/docs/x", "prompt": "Quote the rule"}', "tool_use_id": "t2"}),
            ("tool.completed", "main", {"tool_use_id": "t2", "is_error": True, "preview": "404"}),
            ("agent.text", "main", {"text": "Staging findings now."})], start=1):
        repo.insert_event(conn, job, RuntimeEvent(type=typ, seq=seq, ts=1796800000 + seq, job_id=str(job), agent=agent, data=data))
    story = client.get(f"/api/jobs/{job}/story").json()
    assert story["counts"]["searches"] == 1 and story["counts"]["reads"] == 1 and story["agent"] == "Researcher"
    read = next(s for s in story["steps"] if s["kind"] == "read")
    assert read["text"].startswith("developers.google.com") and read["error"] == "404" and "Quote the rule" in read["detail"]

    trail = client.get(f"/api/claims/{cid}/trail").json()
    assert trail["origin"]["research_job"]["id"] == str(job) and trail["origin"]["counts"]["searches"] == 1
    assert trail["open_flag"] is None

    f = client.post(f"/api/claims/{cid}/flags", json={"kind": "doubtful", "note": "changed?", "recheck": False}).json()
    assert f["status"] == "open" and client.get(f"/api/claims/{cid}/trail").json()["open_flag"]["kind"] == "doubtful"
    assert [x["id"] for x in client.get("/api/flags").json()] == [f["id"]]
    assert client.post(f"/api/claims/{cid}/flags", json={"kind": "nonsense"}).status_code == 409
    assert client.post(f"/api/flags/{f['id']}/resolve", json={"action": "dismiss"}).json()["resolution"] == "dismissed"

    agents = client.get("/api/agents?role=research").json()
    assert {r["kind"] for r in agents["runs"]} <= {"research", "maintenance"} and agents["roles"][0]["role"] == "research"
    assert client.get("/api/live").json() == []
    assert client.get("/api/threads").json() == []
    assert client.get("/api/threads/00000000-0000-0000-0000-000000000000").status_code == 404
    assert client.get("/api/claims/00000000-0000-0000-0000-000000000000/trail").status_code == 404
    assert client.get("/api/nope").status_code == 404
