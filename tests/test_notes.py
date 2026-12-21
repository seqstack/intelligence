"""Notes to a running research run: handed over once, confirmed when read, and never in the way of the run."""

from pathlib import Path

import anyio
import pytest
from claude_agent_sdk.types import AssistantMessage, ResultMessage, SystemMessage, TextBlock, UserMessage
from fastapi.testclient import TestClient

from intelligence.db import repo
from intelligence.profiles import build_prompt, note_message, report_after_notes
from intelligence.runtime import RateLimitMonitor, RuntimeProfile, claude_runtime, run_job
from intelligence.services import notes, trail
from tests.conftest import TEST_DSN
from tests.test_story import play

WS = "wine-sensory-analysis"


@pytest.fixture
def client(conn, monkeypatch):
    monkeypatch.setenv("INTELLIGENCE_DSN", TEST_DSN)
    from intelligence.api import app

    with TestClient(app) as c:
        c.post("/api/seed")
        yield c


def text(s):
    return AssistantMessage(content=[TextBlock(text=s)], model="m")


def result():
    return ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=False, num_turns=1, session_id="s")


INIT = SystemMessage(subtype="init", data={"session_id": "s"})


class FakeClient:
    """Plays ``script``; ``on_note`` is what the model does once it has a note."""

    script: list = []
    on_note: list = []
    deaf = False  # takes a note and never reacts

    def __init__(self, options):
        FakeClient.options, FakeClient.sent = options, []
        self.send, self.recv = anyio.create_memory_object_stream(100)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        self.send.close()
        self.recv.close()

    async def query(self, prompt):
        if isinstance(prompt, str):
            for m in self.script:
                await self.send.send(m)
            return
        async for m in prompt:
            self.sent.append(m)
            if not self.deaf:
                await self.send.send(UserMessage(content=m["message"]["content"], uuid=m["uuid"]))
                for x in self.on_note:
                    await self.send.send(x)

    async def receive_messages(self):
        async for m in self.recv:
            yield m() if callable(m) else m


@pytest.fixture
def fake(monkeypatch, tmp_path):
    monkeypatch.setattr(claude_runtime, "ClaudeSDKClient", FakeClient)
    monkeypatch.setattr(claude_runtime, "NOTE_EVERY_S", 0.01)
    FakeClient.script, FakeClient.on_note, FakeClient.deaf = [], [], False

    def run(box):
        async def go():
            with anyio.fail_after(5):
                return await run_job("Why?", RuntimeProfile(name="t"), workspace_root=Path(tmp_path),
                                     monitor=RateLimitMonitor(), notes=box)
        return anyio.run(go)
    return run


def test_a_note_that_lands_during_the_last_step_still_counts(client, conn, fake):
    job = repo.enqueue_job(conn, WS, "Why?")
    conn.execute("UPDATE research_job SET status = 'running' WHERE id = %s", (job,))
    notes.add(conn, job, "Only since 2020")
    box = notes.NoteBox(conn, job, alone=True)

    def late():
        notes.add(conn, job, "And Roche, please")
        return result()

    FakeClient.script = [INIT, text("The report."), late]
    FakeClient.on_note = [INIT, text("Note: adding Roche.\n\nThe report, with Roche."), result()]
    o = fake(box)
    rows = notes.of_job(conn, job)
    assert all(n["read_at"] for n in rows)
    # The first went in with the request, so only the second is handed over, under its own id.
    assert [m["uuid"] for m in FakeClient.sent] == [str(rows[1]["id"])]
    assert "And Roche, please" in FakeClient.sent[0]["message"]["content"]
    assert [e.data for e in o.events_of("note.read")] == [
        {"note_id": str(rows[0]["id"]), "with_request": True}, {"note_id": str(rows[1]["id"])}]
    assert o.finished_texts == ["The report."] and not o.cancelled
    assert report_after_notes([*o.finished_texts, o.final_text]) == "The report, with Roche."


def test_a_note_nobody_picks_up_does_not_hold_the_run(client, conn, fake, monkeypatch):
    monkeypatch.setattr(claude_runtime, "NOTE_GRACE_S", 0.05)
    job = repo.enqueue_job(conn, WS, "Why?")
    box = notes.NoteBox(conn, job, alone=True)
    notes.add(conn, job, "Too late")
    FakeClient.script, FakeClient.deaf = [INIT, text("The report."), result()], True
    o = fake(box)
    assert o.final_text == "The report." and o.result and not o.cancelled and not o.timed_out
    assert notes.of_job(conn, job)[0]["read_at"] is None


def test_a_broken_note_box_does_not_break_the_run(fake):
    class Broken:
        def new(self): raise RuntimeError("db gone")
        def started(self): return []
        def read(self, i): ...

    FakeClient.script = [INIT, text("The report."), result()]
    o = fake(Broken())
    assert o.final_text == "The report." and o.events_of("note.failed")


def test_sessions_without_notes_ask_for_no_receipts(fake):
    FakeClient.script = [INIT, result()]
    fake(None)
    assert FakeClient.options.extra_args == {}


def test_which_report_is_kept():
    long = "A finding with its source. " * 20
    assert report_after_notes([long, "Note: nothing to change."]) == long.strip()
    assert report_after_notes([long, "**Note:** added.\n\n" + long + "More."]).endswith("More.")
    assert report_after_notes([long, "Note: ok.", "Note: ok again.\nThanks."]) == long.strip()


def test_prompts():
    job = {"id": "0123456789", "prompt": "Why?", "mode": "auto"}
    ws = {"name": "Wine", "description": "d", "config": {}}
    assert "Notes the owner added" not in build_prompt(job, ws)
    p = build_prompt(job, ws, notes=["Only since 2020"])
    assert p.index("Why?") < p.index("- Only since 2020") < p.index("Rules:")
    assert "start a helper" in note_message("x", alone=False) and "yourself" in note_message("x", alone=True)


def test_the_api_takes_notes_only_while_they_can_be_read(client, conn):
    jid = client.post(f"/api/workspaces/{WS}/jobs", json={"prompt": "Why does wine fade?"}).json()["id"]
    url = f"/api/jobs/{jid}/notes"
    assert client.post(url, json={"text": " Red wine only "}).json()["text"] == "Red wine only"
    assert client.post(url, json={"text": "   "}).status_code == 422
    s = client.get(f"/api/jobs/{jid}/story").json()
    assert [(n["text"], n["status"], n["t"]) for n in s["notes"]] == [("Red wine only", "waiting", 0)]
    conn.execute("UPDATE research_job SET status = 'failed' WHERE id = %s", (jid,))
    assert client.post(url, json={"text": "Another"}).status_code == 409
    assert client.get(f"/api/jobs/{jid}/story").json()["notes"][0]["status"] == "missed"
    again = client.post(f"/api/jobs/{jid}/retry").json()["id"]
    assert [n["text"] for n in client.get(f"/api/jobs/{again}/story").json()["notes"]] == ["Red wine only"]
    other = repo.enqueue_job(conn, WS, "Banner", kind="topic_banner")
    assert client.post(f"/api/jobs/{other}/notes", json={"text": "Blue"}).status_code == 409


def test_the_story_says_when_a_note_was_read_and_what_came_of_it(client, conn):
    job = repo.enqueue_job(conn, WS, "Why?")
    n = notes.add(conn, job, "And Roche, please")
    play(conn, job, [
        (0, "job.started", "main", {"profile": "research"}),
        (5, "agent.text", "main", {"text": "Note: this is a heading, not a reply."}),
        (6, "job.completed", "main", {"num_turns": 3}),
        (7, "job.started", "main", {}),
        (7, "note.read", "main", {"note_id": str(n["id"])}),
        (9, "agent.text", "main", {"text": "**Note:** I add a part on Roche.\nStarting."}),
        (20, "job.completed", "main", {"num_turns": 5}),
    ])
    s = trail.job_story(conn, job)
    assert (s["notes"][0]["read_t"], s["notes"][0]["status"], s["notes"][0]["reply"]) == (7, "read", "I add a part on Roche.")
    assert [(x["verb"], x["t"]) for x in s["steps"] if x["kind"] in ("owner", "done")] == [("Read your note", 7), ("Finished", 20)]
    assert s["agents"][0]["to"] == 20
