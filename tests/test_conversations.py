"""Open conversations, Save this and Dive deeper (plans/conversations.md), with the Claude API stubbed."""

import json
import re
from types import SimpleNamespace as NS

import anyio
import pytest

from intelligence.db import repo
from intelligence.jobs import ask as ask_mod
from intelligence.jobs import ask_api, converse
from intelligence.profiles import build_prompt
from intelligence.runtime import anthropic_api
from intelligence.services import GateError
from tests.test_services import claims_from_job, ws  # noqa: F401  (fixture)


@pytest.fixture
def api_key(monkeypatch):
    monkeypatch.setattr(anthropic_api, "_ENV_KEY", "sk-test")


def _usage(searches=0):
    return NS(input_tokens=100, cache_creation_input_tokens=0, cache_read_input_tokens=0, output_tokens=10,
              server_tool_use=NS(web_search_requests=searches))


def _resp(content, stop="end_turn", searches=0):
    return NS(content=content, stop_reason=stop, usage=_usage(searches), model="claude-opus-5-5")


def _json(obj):
    return NS(type="text", text=json.dumps(obj), citations=None)


def _answer(**kw):
    base = {"kind": "planning", "read_as": "", "answerable": "partly", "answer_md": "", "view_md": "", "missing": [],
            "research_prompt": "", "challenge": {"claims": [], "summary": ""}, "pages": [], "follow_ups": []}
    return {**base, **kw}


def _searched(text="Paul Bara Special Club 2016 lists at €76.65.", url="https://shop.example/bara"):
    """What a web search call returns: the search result block, then notes that cite it."""
    cite = NS(type="web_search_result_location", url=url, title="Bara Special Club 2016", cited_text="€76.65")
    return _resp([NS(type="server_tool_use", name="web_search"),
                  NS(type="web_search_tool_result", content=[NS(type="web_search_result", url=url, title="Bara")]),
                  NS(type="text", text=text, citations=[cite])], searches=1)


def _note(conn, ws, text="Vilmart is out of the tasting.", kind="decision"):
    p = conn.execute("INSERT INTO project (workspace_id, title, summary) VALUES (%s, 'Champagne tasting', "
                     "'Ten grower Champagnes for the wine club') RETURNING id", (ws,)).fetchone()
    return conn.execute("INSERT INTO owner_note (workspace_id, project_id, kind, text, reason) "
                        "VALUES (%s, %s, %s, %s, 'never impressed on a visit') RETURNING *",
                        (ws, p["id"], kind, text)).fetchone()


def _text_of(kw):
    parts = [b["text"] for b in kw["system"]] if isinstance(kw["system"], list) else [kw["system"]]
    for m in kw["messages"]:
        c = m["content"]
        parts += [c] if isinstance(c, str) else [b.get("text", "") for b in c if isinstance(b, dict)]
    return "\n".join(parts)


# --------------------------------------------------------------------------- open conversations

def test_open_answer_searches_then_marks_claims_web_and_notes(conn, ws, api_key, monkeypatch):
    claims_from_job(conn, ws)
    note = _note(conn, ws)
    sent = []

    async def create(**kw):
        sent.append(kw)
        if kw.get("tools") and kw["tools"][0]["type"].startswith("web_search"):
            return _searched()
        text = _text_of(kw)
        assert "<web_notes>" in text and "[w1]" in text and "<owner_notes>" in text
        claim = re.findall(r"\[(c[0-9a-f]{8})\]", kw["system"][1]["text"])[0]
        oref = ask_api.note_ref(note["id"])
        return _resp([_json(_answer(answer_md=f"A checked fact [{claim}]. It costs €76.65 [w1]. Vilmart stays out "
                                              f"[{oref}]. I'd open with Moncuit. Made up [w9] [o0badbad0].",
                                    follow_ups=["Which glasses?"]))])
    monkeypatch.setattr(ask_api, "_create", create)
    a = anyio.run(lambda: ask_mod.answer(conn, "Plan a grower Champagne tasting", talk="open"))
    assert a["talk"] == "open"
    assert a["answer_md"] == ("A checked fact [1]. It costs €76.65 [w1]. Vilmart stays out [o1]. "
                              "I'd open with Moncuit. Made up.")
    assert [s["url"] for s in a["web_sources"]] == ["https://shop.example/bara"]
    assert a["notes_used"][0]["text"] == "Vilmart is out of the tasting."
    assert a["notes_used"][0]["project_title"] == "Champagne tasting"
    assert len(a["citations"]) == 1 and a["searches"] == 1
    # One search call, then the answer; the search is billed at a cent on top of tokens.
    assert len(sent) == 2 and "output_config" in sent[1] and "format" in sent[1]["output_config"]
    assert "format" not in sent[0]["output_config"]
    job = repo.get_job(conn, a["job_id"])
    assert job["usage"]["web_searches"] == 1
    assert float(job["notional_cost_usd"]) == pytest.approx(2 * (100 * 4 + 10 * 20) / 1e6 + 0.01)
    t = conn.execute("SELECT mode, web FROM ask_thread WHERE id = %s", (a["thread_id"],)).fetchone()
    assert t == {"mode": "open", "web": True}

    # A follow-up stays open; earlier web and note markers don't leak into its history.
    sent.clear()

    async def create2(**kw):
        sent.append(kw)
        if kw.get("tools") and kw["tools"][0]["type"].startswith("web_search"):
            return _resp([NS(type="text", text="NO_SEARCH", citations=None)])
        assert "[w1]" not in json.dumps(kw["messages"][:-1]) and "[o1]" not in json.dumps(kw["messages"][:-1])
        return _resp([_json(_answer(answer_md="Riedel Veritas would do."))])
    monkeypatch.setattr(ask_api, "_create", create2)
    b = anyio.run(lambda: ask_mod.answer(conn, "Which glasses?", thread_id=a["thread_id"]))
    assert b["talk"] == "open" and b["web_sources"] == [] and b["searches"] == 0


def test_open_conversation_without_web_makes_one_call(conn, ws, api_key, monkeypatch):
    claims_from_job(conn, ws)
    sent = []

    async def create(**kw):
        sent.append(kw)
        assert "tools" not in kw
        assert "thinking partner" in _text_of(kw)
        return _resp([_json(_answer(answer_md="From memory, roughly €40."))])
    monkeypatch.setattr(ask_api, "_create", create)
    a = anyio.run(lambda: ask_mod.answer(conn, "What does Moncuit Delos cost?", talk="open", web=False))
    assert len(sent) == 1 and a["answer_md"] == "From memory, roughly €40."
    assert conn.execute("SELECT web FROM ask_thread WHERE id = %s", (a["thread_id"],)).fetchone()["web"] is False


def test_open_conversation_works_before_there_is_any_knowledge(conn, ws, api_key, monkeypatch):
    async def create(**kw):
        return _resp([_json(_answer(answer_md="Start with chalk versus clay."))])
    monkeypatch.setattr(ask_api, "_create", create)
    with pytest.raises(GateError, match="open conversation"):
        anyio.run(lambda: ask_mod.answer(conn, "How do I plan a tasting?"))
    a = anyio.run(lambda: ask_mod.answer(conn, "How do I plan a tasting?", talk="open", web=False))
    assert a["answer_md"] == "Start with chalk versus clay."


def test_open_needs_the_api(conn, ws):
    claims_from_job(conn, ws)
    with pytest.raises(GateError, match="Claude API"):
        anyio.run(lambda: ask_mod.answer(conn, "Plan a tasting", talk="open"))


def test_knowledge_answers_can_cite_the_owners_notes(conn, ws, api_key, monkeypatch):
    claims_from_job(conn, ws)
    note = _note(conn, ws)
    faded = _note(conn, ws, text="Selosse is too expensive.")
    converse.fade_note(conn, faded["id"])

    async def create(**kw):
        text = _text_of(kw)
        assert "Vilmart is out" in text and "Selosse is too expensive" not in text
        assert kw["system"][-1]["text"].startswith("<owner_notes>")  # after the knowledge, so its cache holds
        return _resp([_json(_answer(kind="other", answerable="yes",
                                    answer_md=f"You ruled out Vilmart [{ask_api.note_ref(note['id'])}]."))])
    monkeypatch.setattr(ask_api, "_create", create)
    a = anyio.run(lambda: ask_mod.answer(conn, "What did I decide about Vilmart?"))
    assert a["talk"] == "knowledge" and a["answer_md"] == "You ruled out Vilmart [o1]."
    assert a["notes_used"][0]["kind"] == "decision"


# --------------------------------------------------------------------------- Save this

def _thread(conn, ws, monkeypatch, answer="Moncuit Delos at about €42 is great value."):
    async def create(**kw):
        return _resp([_json(_answer(answer_md=answer))])
    monkeypatch.setattr(ask_api, "_create", create)
    claims_from_job(conn, ws)
    return anyio.run(lambda: ask_mod.answer(conn, "Plan a grower Champagne tasting", talk="open", web=False))


SAVED = {"title": "Grower Champagne tasting", "summary": "Ten wines in five flights.",
         "body_md": "## Lineup\n\n| # | Wine |\n|---|---|\n| 1 | Moncuit Delos |",
         "notes": [{"kind": "decision", "text": "Vilmart is out of the tasting.", "reason": "Never impressed on a visit.",
                    "about": ["Vilmart"]},
                   {"kind": "judgement", "text": "Laherte Les 7 is a gimmick.", "reason": "", "about": ["Laherte"]}],
         "facts": [{"statement": "Paul Bara was a founding member of the Club Trésors de Champagne in 1971.",
                    "about": "Paul Bara"},
                   {"statement": "Pierre Moncuit uses no reserve wines, even in its non-vintage Champagnes.",
                    "about": "Pierre Moncuit"}]}


def test_save_keeps_the_project_notes_and_sends_facts_to_be_checked(conn, ws, api_key, monkeypatch):
    a = _thread(conn, ws, monkeypatch)
    seen = []

    async def create(**kw):
        seen.append(kw)
        assert kw["output_config"]["format"]["type"] == "json_schema"
        assert "Moncuit Delos at about €42" in kw["messages"][0]["content"]
        return _resp([_json(SAVED)])
    monkeypatch.setattr(ask_api, "_create", create)
    out = anyio.run(lambda: converse.save(conn, a["thread_id"], "medium"))
    # Kept in the encyclopedia: no subject is made for it.
    assert "new_subject" not in out and conn.execute("SELECT count(*) n FROM workspace").fetchone()["n"] == 3
    assert [n["kind"] for n in out["notes"]] == ["decision", "judgement"]
    assert len(out["facts"]) == 2 and out["check_job_id"]
    job = repo.get_job(conn, out["check_job_id"])
    assert job["kind"] == "research" and job["status"] == "queued" and job["mode"] == "auto"
    assert job["input"]["purpose"] == "check_facts" and job["input"]["from_thread"] == str(a["thread_id"])
    assert "1. Paul Bara was a founding member" in job["prompt"] and "None of them is verified" in job["prompt"]
    p = conn.execute("SELECT * FROM project WHERE thread_id = %s", (a["thread_id"],)).fetchone()
    assert p["title"] == "Grower Champagne tasting" and "| 1 | Moncuit Delos |" in p["body_md"]
    assert conn.execute("SELECT workspace_id FROM ask_thread WHERE id = %s",
                        (a["thread_id"],)).fetchone()["workspace_id"] == out["workspace_id"]
    # The helper call is a converse job, so the monthly API budget counts it.
    helper = conn.execute("SELECT * FROM research_job WHERE kind = 'converse'").fetchone()
    assert helper["status"] == "completed" and helper["usage"]["via"] == "api"

    # Saving again: the edited text goes back to Claude, nothing is added twice.
    converse.update_project(conn, p["id"], body_md="## Lineup\n\nMy own edit.")

    async def again(**kw):
        msg = kw["messages"][0]["content"]
        assert "<saved_text>\n## Lineup\n\nMy own edit." in msg
        assert "- decision: Vilmart is out of the tasting." in msg
        assert "- Paul Bara was a founding member" in msg
        more = {**SAVED, "notes": SAVED["notes"] + [{"kind": "preference", "text": "Prefers classic, generous styles.",
                                            "reason": "", "about": []}],
                "facts": SAVED["facts"] + [{"statement": "Gaston Chiquet ferments in stainless steel without oak.",
                                            "about": "Gaston Chiquet"}]}
        return _resp([_json(more)])
    monkeypatch.setattr(ask_api, "_create", again)
    out2 = anyio.run(lambda: converse.save(conn, a["thread_id"]))
    assert [n["text"] for n in out2["notes"]] == ["Prefers classic, generous styles."]
    assert out2["facts"] == ["Gaston Chiquet ferments in stainless steel without oak."]
    assert conn.execute("SELECT count(*) n FROM project").fetchone()["n"] == 1
    assert len(conn.execute("SELECT facts_sent FROM project").fetchone()["facts_sent"]) == 3


def test_deleting_a_project_fades_its_notes(conn, ws, api_key, monkeypatch):
    a = _thread(conn, ws, monkeypatch)

    async def create(**kw):
        return _resp([_json({**SAVED, "facts": []})])
    monkeypatch.setattr(ask_api, "_create", create)
    out = anyio.run(lambda: converse.save(conn, a["thread_id"]))
    assert out["check_job_id"] is None
    assert ask_api.owner_notes(conn)[0].count("Vilmart is out") == 1
    converse.delete_project(conn, out["project"]["id"])
    assert ask_api.owner_notes(conn) == ("", {})
    assert conn.execute("SELECT count(*) n FROM owner_note WHERE faded_at IS NOT NULL").fetchone()["n"] == 2


# --------------------------------------------------------------------------- Dive deeper

def test_dive_deeper_agrees_the_question_then_runs_it_with_the_brief(conn, ws, api_key, monkeypatch):
    a = _thread(conn, ws, monkeypatch)

    async def create(**kw):
        assert "Focus on prices" in kw["messages"][0]["content"]
        return _resp([_json({"brief": "A ten-bottle grower Champagne tasting for a wine club; budget about €1,200.",
                             "questions": [{"question": "Where can the ten bottles be bought in Switzerland now?",
                                            "why": "Decides whether the lineup holds.", "scope": "Swiss merchants"},
                                           {"question": "short", "why": "", "scope": ""}]})])
    monkeypatch.setattr(ask_api, "_create", create)
    q = anyio.run(lambda: converse.deeper_questions(conn, a["thread_id"], "Focus on prices"))
    assert [x["question"] for x in q["questions"]] == ["Where can the ten bottles be bought in Switzerland now?"]
    assert "subject" not in q

    r = anyio.run(lambda: converse.deeper_start(conn, a["thread_id"], q["questions"][0]["question"], "quick"))
    job = repo.get_job(conn, r["id"])
    assert job["mode"] == "quick" and job["input"]["purpose"] == "deeper"
    prompt = build_prompt(job, repo.get_workspace(conn, ws))
    assert "Background: the conversation" in prompt and "budget about €1,200" in prompt

    runs = converse.runs_from(conn, a["thread_id"])
    assert [x["id"] for x in runs] == [r["id"]] and runs[0]["report"] is None
    # When its report is written, Today says so, until the conversation is opened.
    repo.save_report(conn, r["id"], ws, "Three merchants stock eight of the ten.")
    converse.report_ready(conn, job)
    item = conn.execute("SELECT * FROM inbox_item WHERE kind = 'report'").fetchone()
    assert item["title"].startswith("Report ready") and item["detail"]["thread_id"] == str(a["thread_id"])
    thread = ask_mod.get_thread(conn, a["thread_id"])
    assert thread["runs"][0]["report"] == "Three merchants stock eight of the ten."
    assert converse.seen(conn, a["thread_id"]) == 1
    assert conn.execute("SELECT status FROM inbox_item WHERE id = %s", (item["id"],)).fetchone()["status"] == "resolved"


def test_dive_deeper_refuses_a_bad_mode(conn, ws, api_key, monkeypatch):
    a = _thread(conn, ws, monkeypatch)
    with pytest.raises(GateError, match="mode"):
        anyio.run(lambda: converse.deeper_start(conn, a["thread_id"], "What does Bérêche Rive Gauche cost?", "huge"))


def test_a_conversation_without_answers_has_nothing_to_save(conn, ws, api_key):
    t = conn.execute("INSERT INTO ask_thread (title) VALUES ('empty') RETURNING id").fetchone()
    with pytest.raises(GateError, match="no answers"):
        anyio.run(lambda: converse.save(conn, t["id"]))


# --------------------------------------------------------------------------- API

def test_api_projects_notes_and_threads(conn, ws, api_key, monkeypatch):
    from fastapi.testclient import TestClient

    from tests.conftest import TEST_DSN
    monkeypatch.setenv("INTELLIGENCE_DSN", TEST_DSN)
    from intelligence.api import app
    a = _thread(conn, ws, monkeypatch)

    async def create(**kw):
        return _resp([_json({**SAVED, "facts": []})])
    monkeypatch.setattr(ask_api, "_create", create)
    with TestClient(app) as c:
        assert c.patch(f"/api/threads/{a['thread_id']}", json={"web": True}).json()["web"] is True
        assert c.patch(f"/api/threads/{a['thread_id']}", json={"mode": "other"}).status_code == 422
        saved = c.post(f"/api/threads/{a['thread_id']}/save", json={}).json()
        pid = saved["project"]["id"]
        assert c.get("/api/projects").json()[0]["notes"] == 2
        p = c.get(f"/api/projects/{pid}").json()
        assert p["thread_open"] and len(p["notes"]) == 2
        assert c.get(f"/api/threads/{a['thread_id']}").json()["project"]["id"] == pid
        assert any(r["type"] == "project" for r in c.get("/api/search?q=Champagne").json())
        nid = p["notes"][0]["id"]
        assert c.post(f"/api/notes/{nid}/fade", json={}).json()["faded_at"]
        assert c.post(f"/api/notes/{nid}/fade", json={"faded": False}).json()["faded_at"] is None
        assert c.patch(f"/api/projects/{pid}", json={"title": "Champagne evening"}).json()["title"] == "Champagne evening"
        assert c.delete(f"/api/projects/{pid}").json()["ok"]
        assert c.get(f"/api/projects/{pid}").status_code == 404


# --------------------------------------------------------------------------- streamed answers

def test_partial_string_reads_a_field_as_far_as_it_has_come():
    full = json.dumps({"kind": "fact", "answer_md": 'Bara "Special Club" — 1971 ✓ 🍾\nnext', "view_md": ""})
    seen = [ask_api.partial_string(full[:i], "answer_md") for i in range(len(full) + 1)]
    values = [v for v in seen if v is not None]
    assert values[-1] == 'Bara "Special Club" — 1971 ✓ 🍾\nnext'
    # Every value is a prefix of the next: no half escapes, no half surrogate pairs.
    assert all(b.startswith(a) for a, b in zip(values, values[1:]))
    assert ask_api.partial_string('{"kind": "fact", "read_as": "say \\"answer_md\\": \\"x', "answer_md") is None


def test_relay_sends_searches_and_the_answer_as_it_grows():
    text = json.dumps({"kind": "fact", "answer_md": "Moncuit first.", "view_md": ""})

    async def first():
        yield NS(type="content_block_stop", content_block=NS(type="server_tool_use", name="web_search",
                                                             input={"query": "Bara price"}))
        yield NS(type="content_block_stop", content_block=NS(type="server_tool_use", name="code_execution", input={}))
        for i in [*range(0, len(text), 7), len(text)]:
            yield NS(type="text", snapshot=text[:i])

    async def second():  # another Explore round writes the answer again
        yield NS(type="text", snapshot='{"answer_md": "Vilmart')

    got = []
    anyio.run(lambda: ask_api._relay(first(), got.append, True))
    assert got[0] == {"type": "step", "text": "Searching the web for “Bara price”"}
    shown = ""
    for ev in got[1:]:
        assert ev["type"] == "text" and ev["field"] == "answer_md"
        shown = shown[:ev["at"]] + ev["delta"]
    assert shown == "Moncuit first." and len(got) > 3
    again = []
    anyio.run(lambda: ask_api._relay(second(), again.append, True))
    assert again == [{"type": "text", "field": "answer_md", "at": 0, "delta": "Vilmart"}]


def test_ask_stream_sends_steps_then_the_turn(conn, ws, api_key, monkeypatch):
    from fastapi.testclient import TestClient

    from intelligence.api import app
    from tests.conftest import TEST_DSN
    monkeypatch.setenv("INTELLIGENCE_DSN", TEST_DSN)
    claims_from_job(conn, ws)

    async def create(**kw):
        if kw.get("tools") and kw["tools"][0]["type"].startswith("web_search"):
            return _searched()
        if (emit := ask_api.PROGRESS.get()) is not None:
            emit({"type": "text", "field": "answer_md", "at": 0, "delta": "It costs"})
        return _resp([_json(_answer(answer_md="It costs €76.65 [w1]."))])
    monkeypatch.setattr(ask_api, "_create", create)
    with TestClient(app) as c:
        r = c.post("/api/ask/stream", json={"q": "What does Bara Special Club cost?", "talk": "open"})
    assert r.headers["content-type"].startswith("text/event-stream")
    evs = [json.loads(line[5:]) for line in r.text.splitlines() if line.startswith("data:")]
    steps = [e["text"] for e in evs if e["type"] == "step"]
    assert steps[0] == "Deciding whether the web can help" and "Took notes from 1 web page" in steps
    assert any(e["type"] == "text" for e in evs)
    assert evs[-1]["type"] == "done" and evs[-1]["turn"]["answer_md"] == "It costs €76.65 [w1]."
    assert conn.execute("SELECT count(*) AS n FROM ask_thread WHERE id = %s",
                        (evs[-1]["turn"]["thread_id"],)).fetchone()["n"] == 1


def test_ask_stream_reports_why_it_failed(conn, ws, api_key, monkeypatch):
    from fastapi.testclient import TestClient

    from intelligence.api import app
    from tests.conftest import TEST_DSN
    monkeypatch.setenv("INTELLIGENCE_DSN", TEST_DSN)
    with TestClient(app) as c:
        r = c.post("/api/ask/stream", json={"q": "hi"})
    evs = [json.loads(line[5:]) for line in r.text.splitlines() if line.startswith("data:")]
    assert len(evs) == 1 and evs[0]["type"] == "error"
    assert evs[0]["detail"] == "ask a question of at least a few words"


# --------------------------------------------------------------------------- learning plans

def _stage(title, state="later", optional=False, pages=(), covered=""):
    return {"label": "", "title": title, "content": f"What {title} covers.", "why": "", "covered": covered, "optional": optional,
            "state": state, "pages": list(pages)}


def _plan(stages, notes=None, **kw):
    return {**SAVED, "kind": "learning", "title": "Relearning calculus", "status": "Stage 1 is done; Stage 2 is next.",
            "next_steps": ["Derivatives of eˣ and sin x"], "stages": stages,
            "resources": [{"title": "Essence of Calculus", "by": "3Blue1Brown", "kind": "video series", "note": "",
                           "start_here": True}],
            "method": ["About 10 problems by hand per idea"], "open_questions": [], "background_md": "It started with…",
            "body_md": "", "facts": [],
            "notes": notes if notes is not None else [
                {"kind": "decision", "text": "Will follow the staged plan.", "reason": "", "about": [],
                 "inferred": False},
                {"kind": "judgement", "text": "Calculus may matter more than linear algebra for modelling.",
                 "reason": "", "about": [], "inferred": True}], **kw}


def _stage_jobs(conn):
    return conn.execute("SELECT * FROM research_job WHERE input->>'purpose' = 'stage_pages' "
                        "ORDER BY created_at").fetchall()


def test_saving_a_learning_plan_builds_the_current_stage_and_one_ahead(conn, ws, api_key, monkeypatch):
    a = _thread(conn, ws, monkeypatch)
    page = conn.execute("INSERT INTO topic (workspace_id, slug, title) VALUES (%s, 'derivative', 'Derivative') "
                        "RETURNING id", (ws,)).fetchone()["id"]

    async def create(**kw):
        msg = kw["messages"][0]["content"]
        assert f"[{ask_api.page_ref(page)}] Derivative" in msg  # pages Claude may link stages to
        return _resp([_json(_plan([
            _stage("Limits and the derivative", "done", pages=[ask_api.page_ref(page), "p00000000"],
                   covered="Speed at t=3; d/dx x² = 2x."),
            _stage("Rules and uses", "now"), _stage("Taylor series", optional=True), _stage("Integrals"),
            _stage("Next steps")]))])
    monkeypatch.setattr(ask_api, "_create", create)
    out = anyio.run(lambda: converse.save(conn, a["thread_id"]))
    assert out["project"]["kind"] == "learning" and out["building"] == ["Rules and uses", "Integrals"]
    p = converse.get_project(conn, out["project"]["id"])
    assert p["parts"]["status"] == "Stage 1 is done; Stage 2 is next."
    assert p["parts"]["resources"][0]["start_here"] is True
    assert [(s["title"], s["state"]) for s in p["stages"]] == [
        ("Limits and the derivative", "done"), ("Rules and uses", "now"), ("Taylor series", "later"),
        ("Integrals", "later"), ("Next steps", "later")]
    first = p["stages"][0]
    assert [x["title"] for x in first["pages"]] == ["Derivative"] and first["covered"].startswith("Speed")
    assert first["build"] is None and p["stages"][1]["build"]["state"] == "building"
    # One stage ahead skips the optional one; each run is a research run with a brief of the plan and the learner.
    jobs = _stage_jobs(conn)
    assert [j["title"] for j in jobs] == ["Stage 2: Rules and uses · Relearning calculus",
                                          "Stage 4: Integrals · Relearning calculus"]
    j = jobs[1]
    assert j["mode"] == "research" and j["input"]["from_project"] == str(p["id"])
    assert "Earlier stages (assumed known): Limits and the derivative; Rules and uses; Taylor series" in j["prompt"]
    assert "Will follow the staged plan." in j["input"]["brief"]
    assert "Plan a grower Champagne tasting" in j["input"]["brief"]  # the questions asked so far
    assert "Calculus may matter more" not in j["input"]["brief"]  # an inferred note isn't the learner's view yet
    inferred = [n for n in p["notes"] if n["inferred"]]
    assert len(inferred) == 1
    converse.keep_note(conn, inferred[0]["id"])
    assert not any(n["inferred"] for n in converse.get_project(conn, p["id"])["notes"])
    listed = converse.list_projects(conn)[0]
    assert (listed["kind"], listed["stages"], listed["stages_done"], listed["stage_now"]) == \
        ("learning", 5, 1, "Rules and uses")
    assert "Current stage: 2. Rules and uses." in ask_api.owner_notes(conn)[0]


def test_moving_through_stages_builds_one_ahead_and_saving_again_keeps_progress(conn, ws, api_key, monkeypatch):
    a = _thread(conn, ws, monkeypatch)
    plan = [_stage("Limits", "now"), _stage("Rules"), _stage("Taylor", optional=True), _stage("Integrals"),
            _stage("Next steps")]

    async def create(**kw):
        return _resp([_json(_plan(plan, notes=[]))])
    monkeypatch.setattr(ask_api, "_create", create)
    pid = anyio.run(lambda: converse.save(conn, a["thread_id"]))["project"]["id"]
    assert [j["title"].split(" ·")[0] for j in _stage_jobs(conn)] == ["Stage 1: Limits", "Stage 2: Rules"]
    ids = {s["title"]: s["id"] for s in converse.get_project(conn, pid)["stages"]}

    # Done with Limits: Rules becomes current and Integrals (past the optional Taylor) is built ahead.
    now = converse.set_stage(conn, pid, ids["Limits"], "done")
    assert now["title"] == "Rules"
    assert [j["title"].split(" ·")[0] for j in _stage_jobs(conn)][-1] == "Stage 4: Integrals"
    assert len(_stage_jobs(conn)) == 3
    # Starting a later stage by hand hands over: the earlier current one is done.
    converse.set_stage(conn, pid, ids["Integrals"], "now")
    states = {s["title"]: s["state"] for s in converse.get_project(conn, pid)["stages"]}
    assert states == {"Limits": "done", "Rules": "done", "Taylor": "later", "Integrals": "now", "Next steps": "later"}
    assert len(_stage_jobs(conn)) == 4  # Next steps, one ahead of Integrals

    # A stage that is being built can't be built twice; once its run failed it can be built again.
    with pytest.raises(GateError, match="already being built"):
        converse.build_stage(conn, pid, ids["Integrals"])
    conn.execute("UPDATE research_job SET status = 'failed' WHERE id = (SELECT research_job_id FROM project_stage "
                 "WHERE id = %s)", (ids["Integrals"],))
    assert converse.get_project(conn, pid)["stages"][3]["build"]["state"] == "failed"
    converse.build_stage(conn, pid, ids["Integrals"])
    assert len(_stage_jobs(conn)) == 5

    # Saving again, the conversation still says Limits is current: the owner's progress stands, nothing is rebuilt.
    anyio.run(lambda: converse.save(conn, a["thread_id"]))
    after = {s["title"]: s["state"] for s in converse.get_project(conn, pid)["stages"]}
    assert after == states and len(_stage_jobs(conn)) == 5


def test_api_moves_stages(conn, ws, api_key, monkeypatch):
    from fastapi.testclient import TestClient

    from intelligence.api import app
    from tests.conftest import TEST_DSN
    monkeypatch.setenv("INTELLIGENCE_DSN", TEST_DSN)
    a = _thread(conn, ws, monkeypatch)

    async def create(**kw):
        return _resp([_json(_plan([_stage("Limits", "now"), _stage("Rules"), _stage("Integrals")], notes=[]))])
    monkeypatch.setattr(ask_api, "_create", create)
    pid = anyio.run(lambda: converse.save(conn, a["thread_id"]))["project"]["id"]
    with TestClient(app) as c:
        p = c.get(f"/api/projects/{pid}").json()
        assert p["added"] == {"claims": 0, "pages": 0} and p["turns"] == 1
        r = c.post(f"/api/projects/{pid}/stages/{p['stages'][0]['id']}", json={"state": "done"}).json()
        assert [s["state"] for s in r["stages"]] == ["done", "now", "later"]
        assert r["stages"][2]["build"]["state"] == "building"
        assert c.post(f"/api/projects/{pid}/stages/{p['stages'][0]['id']}", json={"state": "maybe"}).status_code == 409
        assert c.patch(f"/api/projects/{pid}", json={"status": "Stage 2 under way."}).json()["parts"]["status"] \
            == "Stage 2 under way."


# --------------------------------------------------------------------------- stage lessons

PLOT = '```plot\n{"x": [0, 6.3], "curves": [{"f": "sin(x)", "label": "sin x"}]}\n```\nFigure: the slope is 0 at the peak.'
# Formulas are LaTeX; resolving citations must leave them alone, square brackets and all.
TEX = "Since \\(\\sqrt{x} = x^{1/2}\\) on \\([0, 1]\\):\n\n\\[ \\frac{d}{dx} x^{1/2} = \\frac{1}{2\\sqrt{x}} \\]\n\n"


def _lesson_plan(conn, ws, monkeypatch):
    """A learning plan whose current stage has a page with a claim on it. Returns (project id, stage ids by title,
    the claim's id)."""
    _, claims = claims_from_job(conn, ws)
    page = conn.execute("INSERT INTO topic (workspace_id, slug, title) VALUES (%s, 'product-rule', 'Product rule') "
                        "RETURNING id", (ws,)).fetchone()["id"]
    cid = str(claims[0]["claim_id"])
    conn.execute("INSERT INTO claim_topic (claim_id, topic_id) VALUES (%s, %s)", (cid, page))
    a = _thread(conn, ws, monkeypatch)

    async def create(**kw):
        return _resp([_json(_plan([_stage("Limits", "done", covered="Speed at t=3; d/dx x² = 2x."),
                                   _stage("Rules", "now", pages=[ask_api.page_ref(page)]), _stage("Integrals")],
                                  notes=[]))])
    monkeypatch.setattr(ask_api, "_create", create)
    pid = anyio.run(lambda: converse.save(conn, a["thread_id"]))["project"]["id"]
    ids = {s["title"]: s["id"] for s in converse.get_project(conn, pid)["stages"]}
    return pid, ids, cid


def test_a_lesson_is_its_own_conversation_and_knows_the_stage_not_the_planning_chat(conn, ws, api_key, monkeypatch):
    from intelligence.jobs import lesson
    pid, ids, cid = _lesson_plan(conn, ws, monkeypatch)
    t = lesson.open_lesson(conn, pid, ids["Rules"])
    assert (t["mode"], t["web"], str(t["stage_id"])) == ("open", False, str(ids["Rules"]))
    assert t["title"] == "Lesson: Stage 2 · Rules"
    assert lesson.open_lesson(conn, pid, ids["Rules"])["id"] == t["id"]  # one per stage
    with pytest.raises(GateError, match="another project"):
        lesson.open_lesson(conn, ids["Rules"], ids["Rules"])
    seen = []

    async def create(**kw):
        seen.append(kw)
        return _resp([_json(_answer(answer_md=f"The product rule: (fg)′ = f′g + fg′ [{ask_api.claim_ref(cid)}].\n\n"
                                              + TEX + PLOT))])
    monkeypatch.setattr(ask_api, "_create", create)
    r = anyio.run(lambda: ask_mod.answer(conn, lesson.START, thread_id=t["id"]))
    system = "\n".join(b["text"] for b in seen[0]["system"])
    msg = _text_of(seen[0])
    assert "You are the owner's tutor" in system and "```plot" in system  # how to teach, and the figures it may draw
    assert "- Stage 2: Rules — this lesson" in system and "What it taught: Speed at t=3" in system
    assert "<map>" not in system  # not the whole encyclopedia's map: the stage's pages
    assert "# This stage's pages" in msg and f"[{ask_api.claim_ref(cid)}]" in msg
    assert "Plan a grower Champagne tasting" not in msg + system  # the planning conversation stays out
    assert seen[0]["tools"]  # it can still look further
    assert r["mode"] == "lesson" and len(r["citations"]) == 1 and r["answer_md"].endswith(TEX + PLOT)
    assert "\\(" in system and "Never use $" in system  # formulas in LaTeX, never between dollars
    job = conn.execute("SELECT title FROM research_job WHERE id = %s", (r["job_id"],)).fetchone()
    assert job["title"] == "Lesson: Stage 2 · Rules: Start the lesson."

    # A follow-up sees this lesson's turns only, and the stage shows its lesson; Ask's list doesn't.
    anyio.run(lambda: ask_mod.answer(conn, "Why isn't it just f′g′?", thread_id=t["id"]))
    assert [m["role"] for m in seen[1]["messages"]][:2] == ["user", "assistant"]
    assert seen[1]["messages"][0]["content"] == lesson.START
    assert all(x["id"] != t["id"] for x in ask_mod.list_threads(conn))
    st = next(s for s in converse.get_project(conn, pid)["stages"] if s["title"] == "Rules")
    assert st["lesson"]["id"] == t["id"] and st["lesson"]["turns"] == 2


def test_finishing_a_stage_keeps_what_its_lesson_taught_for_the_next(conn, ws, api_key, monkeypatch):
    from intelligence.jobs import lesson
    pid, ids, cid = _lesson_plan(conn, ws, monkeypatch)
    t = lesson.open_lesson(conn, pid, ids["Rules"])

    async def teach(**kw):
        return _resp([_json(_answer(answer_md="Product rule, with the growing rectangle."))])
    monkeypatch.setattr(ask_api, "_create", teach)
    anyio.run(lambda: ask_mod.answer(conn, lesson.START, thread_id=t["id"]))

    async def summary(**kw):
        assert "Product rule, with the growing rectangle." in kw["messages"][0]["content"]
        return _resp([_json({"learned": "You learned the product rule and why it isn't f′g′."})])
    monkeypatch.setattr(ask_api, "_create", summary)
    out = anyio.run(lambda: lesson.finish(conn, pid, ids["Rules"]))
    assert out["problem"] is None and out["current"]["title"] == "Integrals"
    stages = {s["title"]: s for s in converse.get_project(conn, pid)["stages"]}
    assert stages["Rules"]["state"] == "done" and stages["Rules"]["learned"].startswith("You learned the product rule")
    assert conn.execute("SELECT count(*) n FROM research_job WHERE kind = 'converse' AND title LIKE 'Lesson summary%%'"
                        ).fetchone()["n"] == 1
    # The next lesson builds on it.
    st, project, stages = lesson._stage(conn, ids["Integrals"])
    nxt = lesson.brief(project, stages, st)
    assert "What it taught: You learned the product rule" in nxt

    # No lesson: nothing to summarise, no call. A summary that fails still leaves the stage done.
    async def boom(**kw):
        raise GateError("The Claude API is rate limited right now; try again in a minute.")
    monkeypatch.setattr(ask_api, "_create", boom)
    assert anyio.run(lambda: lesson.finish(conn, pid, ids["Integrals"]))["problem"] is None
    converse.set_stage(conn, pid, ids["Rules"], "now")
    out = anyio.run(lambda: lesson.finish(conn, pid, ids["Rules"]))
    assert "rate limited" in out["problem"]
    assert next(s for s in converse.get_project(conn, pid)["stages"] if s["title"] == "Rules")["state"] == "done"


def test_api_opens_a_lesson_and_finishes_a_stage(conn, ws, api_key, monkeypatch):
    from fastapi.testclient import TestClient

    from intelligence.api import app
    from tests.conftest import TEST_DSN
    monkeypatch.setenv("INTELLIGENCE_DSN", TEST_DSN)
    pid, ids, _ = _lesson_plan(conn, ws, monkeypatch)
    with TestClient(app) as c:
        t = c.post(f"/api/projects/{pid}/stages/{ids['Rules']}/lesson").json()
        assert t["stage_id"] == str(ids["Rules"])
        assert c.post(f"/api/projects/{pid}/stages/{ids['Rules']}/lesson").json()["id"] == t["id"]
        r = c.post(f"/api/projects/{pid}/stages/{ids['Rules']}/finish").json()
        assert [s["state"] for s in r["stages"]] == ["done", "done", "now"]
        assert r["finished"]["learned"] is None  # an unused lesson has nothing to keep


# --------------------------------------------------------------------------- quizzes in a lesson

def _q(kind, prompt, **kw):
    base = {"kind": kind, "prompt": prompt, "choices": [], "correct": [], "value": "", "tolerance": 0, "variable": "",
            "plus_c": False, "answer_md": "", "explanation_md": "", "claims": []}
    return {**base, **kw}


def _taught_lesson(conn, ws, monkeypatch):
    from intelligence.jobs import lesson
    pid, ids, cid = _lesson_plan(conn, ws, monkeypatch)
    t = lesson.open_lesson(conn, pid, ids["Rules"])

    async def teach(**kw):
        return _resp([_json(_answer(answer_md=f"The product rule: (fg)′ = f′g + fg′ [{ask_api.claim_ref(cid)}]."))])
    monkeypatch.setattr(ask_api, "_create", teach)
    anyio.run(lambda: ask_mod.answer(conn, lesson.START, thread_id=t["id"]))
    return pid, ids, cid, t


def test_a_quiz_is_marked_at_once_and_keeps_its_answers_until_answered(conn, ws, api_key, monkeypatch):
    from intelligence.jobs import quiz
    pid, ids, cid, t = _taught_lesson(conn, ws, monkeypatch)
    ref = ask_api.claim_ref(cid)
    seen = []

    async def write(**kw):
        seen.append(kw)
        return _resp([_json({"title": "Product rule", "questions": [
            _q("choice", "Which is its own derivative?", choices=["\\(x^2\\)", "\\(e^x\\)", "\\(\\sin x\\)"],
               correct=[1], answer_md="\\(e^x\\)", explanation_md=f"Its slope equals its height [{ref}].",
               claims=[ref, "cdeadbeef"]),
            _q("number", "Slope of \\(\\sin x\\) at \\(x = \\pi/2\\)?", value="0", answer_md="0"),
            _q("number", "What is \\(\\int_0^{\\pi} \\sin x\\,dx\\)?", value="2", answer_md="2"),
            _q("formula", "Differentiate \\(x^2 \\sin x\\).", value="2*x*sin(x) + x^2*cos(x)", variable="x",
               answer_md="\\(2x\\sin x + x^2\\cos x\\)"),
            _q("formula", "Integrate \\(x^2\\).", value="x^3/3", variable="x", plus_c=True, answer_md="x³/3 + C"),
            _q("written", "Why isn't \\((fg)'\\) just \\(f'g'\\)?", answer_md="Both factors change at once."),
            _q("formula", "Broken", value="2x +", variable="x"),   # can't be marked: left out
            _q("choice", "No right option", choices=["a", "b"], correct=[]),  # left out too
        ]})])
    monkeypatch.setattr(ask_api, "_create", write)
    z = anyio.run(lambda: quiz.make(conn, t["id"]))
    msg = _text_of(seen[0])
    assert "Write 4 questions on what <taught> has covered so far" in seen[0]["system"]
    assert "<taught>" in msg and "The product rule" in msg and f"[{ref}]" in msg
    assert [q["kind"] for q in z["questions"]] == ["choice", "number", "number", "formula", "formula", "written"]
    assert (z["title"], z["total"], z["answered"], z["scope"]) == ("Product rule", 6, 0, "so_far")
    # Nothing gives the answers away before they are answered.
    page = json.dumps(z, default=str)
    assert "2*x*sin(x)" not in page and "explanation" not in json.dumps(z["questions"][0], default=str)
    assert all(not q["revealed"] and "answer_md" not in q for q in z["questions"])
    q1, q2, q3, q4, q5, q6 = (q["id"] for q in z["questions"])

    z = anyio.run(lambda: quiz.answer(conn, q1, choices=[1]))
    first = z["questions"][0]
    assert first["result"] == "right" and first["revealed"] and first["correct"] == [1]
    assert first["explanation_md"] == "Its slope equals its height."  # markers come out; the claim is listed instead
    assert [str(c["claim_id"]) for c in first["claims"]] == [cid]
    assert anyio.run(lambda: quiz.answer(conn, q2, text="1"))["questions"][1]["result"] == "wrong"
    with pytest.raises(GateError, match="already answered"):
        anyio.run(lambda: quiz.answer(conn, q2, text="0"))
    with pytest.raises(GateError, match="can't be read as a number"):
        anyio.run(lambda: quiz.answer(conn, q3, text="two"))  # a typo isn't kept: fix it and answer again
    assert anyio.run(lambda: quiz.answer(conn, q3, text="1.999"))["questions"][2]["result"] == "right"
    assert anyio.run(lambda: quiz.answer(conn, q4, text="x(2sin x + x cos(x))"))["questions"][3]["result"] == "right"
    z = anyio.run(lambda: quiz.answer(conn, q5, text="x³/3"))
    assert z["questions"][4]["result"] == "right" and "+ C" in z["questions"][4]["feedback"]
    assert not z["finished_at"]

    async def mark(**kw):
        assert "<answer>\nBecause both sides grow.\n</answer>" in kw["messages"][0]["content"]
        assert "Both factors change at once." in kw["messages"][0]["content"]
        return _resp([_json({"result": "partly", "feedback": "Right idea; the corner \\(\\Delta f\\Delta g\\) is tiny."})])
    monkeypatch.setattr(ask_api, "_create", mark)
    z = anyio.run(lambda: quiz.answer(conn, q6, text="Because both sides grow."))
    assert (z["right"], z["partly"], z["missed"], z["total"]) == (4, 1, 2, 6)
    assert z["finished_at"] and z["questions"][5]["feedback"].startswith("Right idea")
    assert z["cost_usd"] > 0  # writing it and marking the written answer

    # The plan shows it; the lesson's next answer sees what was missed; the stage summary keeps it.
    st = next(s for s in converse.get_project(conn, pid)["stages"] if s["title"] == "Rules")
    assert st["quiz"]["right"] == 4 and st["quiz"]["total"] == 6 and st["quiz"]["to_retry"] == 2
    assert ask_mod.get_thread(conn, t["id"])["quizzes"][0]["id"] == z["id"]
    text = quiz.results_text(conn, t["id"])
    assert "4 of 6 right" in text and "WRONG: Slope of" in text and "Owner answered: 1" in text
    seen.clear()

    async def teach(**kw):
        seen.append(kw)
        return _resp([_json(_answer(answer_md="Back to slopes."))])
    monkeypatch.setattr(ask_api, "_create", teach)
    anyio.run(lambda: ask_mod.answer(conn, "Next part, please.", thread_id=t["id"]))
    assert "<quizzes>" in _text_of(seen[0]) and "WRONG: Slope of" in _text_of(seen[0])


def test_a_retry_is_a_fresh_quiz_and_the_old_one_stays(conn, ws, api_key, monkeypatch):
    from intelligence.jobs import lesson, quiz
    pid, ids, cid, t = _taught_lesson(conn, ws, monkeypatch)

    async def write(**kw):
        return _resp([_json({"title": "Slopes", "questions": [
            _q("number", "Slope of \\(\\sin x\\) at 0?", value="1", answer_md="1"),
            _q("number", "Slope of \\(x^2\\) at 3?", value="6", answer_md="6")]})])
    monkeypatch.setattr(ask_api, "_create", write)
    z = anyio.run(lambda: quiz.make(conn, t["id"]))
    with pytest.raises(GateError, match="nothing to retry"):
        anyio.run(lambda: quiz.make(conn, t["id"], "retry", z["id"]))
    anyio.run(lambda: quiz.answer(conn, z["questions"][0]["id"], text="0"))
    z = quiz.finish(conn, z["id"])  # the second is left: skipped, its answer shown
    assert z["finished_at"] and z["skipped"] == 1 and z["questions"][1]["revealed"]
    assert z["questions"][1]["answer_md"] == "6"
    seen = []

    async def again(**kw):
        seen.append(kw)
        return _resp([_json({"title": "Retry: slopes", "questions": [
            _q("number", "Slope of \\(\\cos x\\) at \\(\\pi/2\\)?", value="-1", answer_md="-1")]})])
    monkeypatch.setattr(ask_api, "_create", again)
    r = anyio.run(lambda: quiz.make(conn, t["id"], "retry", z["id"]))
    assert "<missed>" in _text_of(seen[0]) and "The owner answered: 0" in _text_of(seen[0])
    missed = seen[0]["messages"][0]["content"].split("<missed>\n")[1].split("</missed>")[0]
    assert "Slope of \\(\\sin x\\)" in missed and "Slope of \\(x^2\\)" not in missed  # skipped isn't missed
    assert r["scope"] == "retry" and str(r["retry_of"]) == str(z["id"]) and r["total"] == 1
    assert quiz.view(conn, quiz._quiz(conn, z["id"]))["retried_by"] == r["id"]
    st = next(s for s in converse.get_project(conn, pid)["stages"] if s["title"] == "Rules")
    assert st["quiz"]["count"] == 2 and st["quiz"]["to_retry"] == 0
    anyio.run(lambda: quiz.answer(conn, r["questions"][0]["id"], text="-1"))
    assert "a retry of missed questions): 1 of 1 right" in quiz.results_text(conn, t["id"])

    # A quiz on the whole stage before marking it done; its results go into what the stage taught.
    async def stage(**kw):
        assert "about to mark this stage done. Write 5 questions" in kw["system"]
        return _resp([_json({"title": "Stage 2", "questions": [_q("number", "\\(2+2\\)?", value="4", answer_md="4")]})])
    monkeypatch.setattr(ask_api, "_create", stage)
    s = anyio.run(lambda: quiz.make(conn, t["id"], "stage"))
    assert s["scope"] == "stage"

    async def summary(**kw):
        assert "<quizzes>" in kw["messages"][0]["content"] and "still found hard" in kw["system"]
        return _resp([_json({"learned": "You learned the product rule; slopes at peaks were hard."})])
    monkeypatch.setattr(ask_api, "_create", summary)
    assert anyio.run(lambda: lesson.finish(conn, pid, ids["Rules"]))["learned"].endswith("were hard.")

    quiz.hide(conn, s["id"])
    assert [x["id"] for x in quiz.for_thread(conn, t["id"])] == [z["id"], r["id"]]
    assert conn.execute("SELECT count(*) n FROM quiz WHERE thread_id = %s", (t["id"],)).fetchone()["n"] == 3


def test_quizzes_belong_to_lessons_and_need_something_taught(conn, ws, api_key, monkeypatch):
    from intelligence.jobs import lesson, quiz
    pid, ids, _ = _lesson_plan(conn, ws, monkeypatch)
    t = lesson.open_lesson(conn, pid, ids["Rules"])
    with pytest.raises(GateError, match="hasn't taught anything yet"):
        anyio.run(lambda: quiz.make(conn, t["id"]))
    plain = conn.execute("INSERT INTO ask_thread (workspace_id, title) VALUES (%s, 'Chat') RETURNING id", (ws,)
                         ).fetchone()["id"]
    with pytest.raises(GateError, match="part of a stage's lesson"):
        anyio.run(lambda: quiz.make(conn, plain))


def test_api_makes_and_answers_a_quiz(conn, ws, api_key, monkeypatch):
    from fastapi.testclient import TestClient

    from intelligence.api import app
    from tests.conftest import TEST_DSN
    monkeypatch.setenv("INTELLIGENCE_DSN", TEST_DSN)
    pid, ids, cid, t = _taught_lesson(conn, ws, monkeypatch)

    async def write(**kw):
        assert kw["output_config"]["effort"] == "medium"
        return _resp([_json({"title": "Quick", "questions": [
            _q("choice", "Pick all that are their own derivative", choices=["\\(e^x\\)", "\\(0\\)", "\\(x\\)"],
               correct=[0, 1], answer_md="\\(e^x\\) and \\(0\\)")]})])
    monkeypatch.setattr(ask_api, "_create", write)
    with TestClient(app) as c:
        z = c.post(f"/api/threads/{t['id']}/quiz", json={"effort": "medium"}).json()
        q = z["questions"][0]
        assert q["multiple"] and "correct" not in q
        bad = c.post(f"/api/quiz-questions/{q['id']}/answer", json={"choices": []})
        assert bad.status_code == 409 and "pick an answer" in bad.json()["detail"]
        z = c.post(f"/api/quiz-questions/{q['id']}/answer", json={"choices": [0]}).json()
        assert z["questions"][0]["result"] == "wrong" and z["questions"][0]["correct"] == [0, 1]
        assert c.get(f"/api/threads/{t['id']}").json()["quizzes"][0]["id"] == z["id"]
        assert c.delete(f"/api/quizzes/{z['id']}").json() == {"ok": True}
        assert c.get(f"/api/threads/{t['id']}").json()["quizzes"] == []


def test_a_formula_answer_reads_after_equals_and_claude_can_mark_what_the_app_cant(conn, ws, api_key, monkeypatch):
    from intelligence.jobs import quiz
    pid, ids, cid, t = _taught_lesson(conn, ws, monkeypatch)
    seen = []

    async def write(**kw):
        seen.append(kw)
        return _resp([_json({"title": "Powers", "questions": [
            _q("formula", "Give \\(f'(x)\\) for \\(f(x) = x^{7/3}\\).", value="7/3*x^(4/3)", variable="x",
               answer_md="\\(\\tfrac{7}{3}x^{4/3}\\)"),
            _q("formula", "Rewrite, then differentiate.", value="7/3*x^(4/3)", variable="x",
               answer_md="\\(x^{7/3}\\), so \\(f'(x) = \\tfrac{7}{3}x^{4/3}\\)")]})])
    monkeypatch.setattr(ask_api, "_create", write)
    z = anyio.run(lambda: quiz.make(conn, t["id"]))
    assert "asks for exactly one result" in seen[0]["system"]
    q1, q2 = (q["id"] for q in z["questions"])
    assert anyio.run(lambda: quiz.answer(conn, q1, text="f'(x) = 7/3x^(4/3)"))["questions"][0]["result"] == "right"
    with pytest.raises(GateError, match="can't be read as a formula"):
        anyio.run(lambda: quiz.answer(conn, q2, text="x^(7/3) and 7/3x^(4/3)"))

    async def mark(**kw):
        assert "couldn't read itself" in kw["system"] and "x^(7/3) and 7/3x^(4/3)" in kw["messages"][0]["content"]
        return _resp([_json({"result": "right", "feedback": "Both steps are right."})])
    monkeypatch.setattr(ask_api, "_create", mark)
    z = anyio.run(lambda: quiz.answer(conn, q2, text="x^(7/3) and 7/3x^(4/3)", by_claude=True))
    q = z["questions"][1]
    assert q["result"] == "right" and q["answer"] == {"text": "x^(7/3) and 7/3x^(4/3)", "by_claude": True}
    assert q["feedback"] == "Both steps are right."


def test_a_lesson_answer_cut_off_inside_a_figure_keeps_its_text_and_says_so(conn, ws, api_key, monkeypatch):
    from intelligence.jobs import lesson
    assert lesson.cut_figure("Text.\n\n" + PLOT) == ("Text.\n\n" + PLOT, False)
    pid, ids, cid = _lesson_plan(conn, ws, monkeypatch)
    t = lesson.open_lesson(conn, pid, ids["Rules"])
    cut = "So \\(\\cos\\frac{2\\pi}{3} = -\\frac12\\).\n\n```svg\n<svg viewBox=\"0 0 400 260\"><line class=\"muted\" x1="

    async def create(**kw):
        assert "single quotes" in "\n".join(b["text"] for b in kw["system"])
        return _resp([_json(_answer(answer_md=cut))])
    monkeypatch.setattr(ask_api, "_create", create)
    r = anyio.run(lambda: ask_mod.answer(conn, "Draw the unit circle.", thread_id=t["id"]))
    assert r["answer_md"].startswith("So \\(\\cos\\frac{2\\pi}{3} = -\\frac12\\).\n\n*The sketch was cut off")
    assert "<svg" not in r["answer_md"] and "Draw it" in r["answer_md"]


def test_a_one_character_reply_goes_through_in_a_conversation(conn, ws, api_key, monkeypatch):
    pid, ids, cid, t = _taught_lesson(conn, ws, monkeypatch)
    seen = []

    async def create(**kw):
        seen.append(kw)
        return _resp([_json(_answer(answer_md="Right: \\(s = r\\theta = 6\\) m."))])
    monkeypatch.setattr(ask_api, "_create", create)
    r = anyio.run(lambda: ask_mod.answer(conn, "6", thread_id=t["id"]))
    assert r["turns"][-1]["question"] == "6" if "turns" in r else r["question"] == "6"
    with pytest.raises(GateError, match="write something first"):
        anyio.run(lambda: ask_mod.answer(conn, "  ", thread_id=t["id"]))
    with pytest.raises(GateError, match="at least a few words"):
        anyio.run(lambda: ask_mod.answer(conn, "6"))  # a new conversation still needs a question
