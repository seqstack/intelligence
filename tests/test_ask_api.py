"""Ask over the Claude API: the key, keeping it away from Claude Code, the knowledge snapshot, and a stubbed call."""

import os
import re

import anyio
import pytest
from psycopg.types.json import Jsonb

from intelligence.jobs import ask as ask_mod
from intelligence.jobs import ask_api
from intelligence.runtime import anthropic_api
from intelligence.services import GateError
from tests.test_services import claims_from_job, ws  # noqa: F401  (fixture)


def _key_file(tmp_path, mode=0o600, text="sk-test-key"):
    d = tmp_path / "config"
    d.mkdir(exist_ok=True)
    p = d / "anthropic_api_key"
    p.write_text(text + "\n")
    os.chmod(p, mode)
    return p


# --------------------------------------------------------------------------- key

def test_no_key_means_not_configured():
    key, _, problem = anthropic_api.load_key()
    assert key is None and problem is None and not anthropic_api.configured()


def test_key_file_must_be_private(tmp_path):
    p = _key_file(tmp_path, mode=0o644)
    key, _, problem = anthropic_api.load_key()
    assert key is None and "chmod 600" in problem
    os.chmod(p, 0o600)
    key, source, problem = anthropic_api.load_key()
    assert key == "sk-test-key" and source == str(p) and problem is None


def test_environment_and_systemd_credential_come_first(tmp_path, monkeypatch):
    _key_file(tmp_path, text="from-file")
    cred = tmp_path / "creds"
    cred.mkdir()
    (cred / "anthropic_api_key").write_text("from-systemd")
    os.chmod(cred / "anthropic_api_key", 0o600)
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(cred))
    assert anthropic_api.load_key()[:2] == ("from-systemd", "systemd credential")
    monkeypatch.setenv("INTELLIGENCE_ANTHROPIC_API_KEY", "from-env")
    assert anthropic_api.load_key()[:2] == ("from-env", "environment")


def test_key_from_environment_survives_the_scrub(monkeypatch):
    monkeypatch.setattr(anthropic_api, "_ENV_KEY", "captured-at-start")
    anthropic_api.scrub_subscription_env()
    assert anthropic_api.load_key()[0] == "captured-at-start"


def test_claude_code_sessions_never_get_api_credentials(monkeypatch, tmp_path):
    from intelligence.runtime.claude_runtime import RuntimeProfile, build_options
    for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE", "INTELLIGENCE_ANTHROPIC_API_KEY"):
        monkeypatch.setenv(k, "secret")
    profile = RuntimeProfile(name="t", env={"ANTHROPIC_API_KEY": "x", "KEEP": "1"})
    opts = build_options(profile, tmp_path, "job", lambda s: None, None)
    for k in anthropic_api.SUBSCRIPTION_UNSAFE_ENV:
        assert k not in os.environ and k not in opts.env
    assert opts.env["KEEP"] == "1"


def test_cost_and_budget(conn, ws):
    usage = {"input_tokens": 1000, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 80000,
             "output_tokens": 500}
    assert anthropic_api.cost_usd("claude-opus-5-5", usage) == pytest.approx((1000 * 4 + 80000 * 0.2 + 500 * 20) / 1e6)
    conn.execute("""INSERT INTO research_job (workspace_id, prompt, kind, title, status, usage, notional_cost_usd)
                    VALUES (%s, 'q', 'ask', 'Ask: q', 'completed', %s, 25)""", (ws, Jsonb({"via": "api"})))
    with pytest.raises(GateError, match="budget"):
        anthropic_api.check_budget(conn)


# --------------------------------------------------------------------------- snapshot

def test_snapshot_is_deterministic_and_complete(conn, ws):
    job, accepted = claims_from_job(conn, ws)
    a, b = ask_api.snapshot(conn), ask_api.snapshot(conn)
    assert a["text"] == b["text"] and a["claims"] == len(a["refs"]) > 0
    for ref in a["refs"]:
        assert f"[{ref}]" in a["text"]
    assert "<research_log>" in a["text"] and "seo basics" in a["text"]


# --------------------------------------------------------------------------- answering

@pytest.fixture
def api_key(monkeypatch):
    monkeypatch.setattr(anthropic_api, "_ENV_KEY", "sk-test")


def _fake_call(answers):
    seen = []

    async def call(snap_text, history, question, effort="low", **kw):
        seen.append({"history": history, "question": question, "snap": snap_text, "effort": effort, **kw})
        out = answers.pop(0)
        refs = re.findall(r"\[(c[0-9a-f]{8})\]", snap_text)
        return out(refs), {"via": "api", "model": "claude-opus-5-5", "input_tokens": 10,
                           "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0, "output_tokens": 5,
                           "ms": 1, "cost_usd": 0.0123}
    return call, seen


def _out(**kw):
    base = {"kind": "fact", "read_as": "", "answerable": "yes", "answer_md": "", "view_md": "", "missing": [],
            "research_prompt": "", "challenge": {"claims": [], "summary": ""}, "pages": [], "follow_ups": []}
    return {**base, **kw}


def test_api_answer_cites_records_cost_and_keeps_view_apart(conn, ws, api_key, monkeypatch):
    claims_from_job(conn, ws)
    call, seen = _fake_call([
        lambda refs: _out(answer_md=f"Noindex removes it [{refs[0]}]. Also [c00000000]. And [{refs[1]}].",
                          view_md=f"I would check canonicals next [{refs[0]}].", follow_ups=["Why?", " "],
                          challenge={"claims": [refs[1], "cdeadbeef"], "summary": "Owner says otherwise."}),
        lambda refs: _out(answer_md=f"Because of the directive [{refs[0]}].", kind="other"),
    ])
    monkeypatch.setattr(ask_api, "call", call)
    a = anyio.run(ask_mod.answer, conn, "Does a robots noindex directive exclude a product page?")
    assert a["mode"] == "whole" and a["answer_md"] == "Noindex removes it [1]. Also. And [2]."
    assert [c["n"] for c in a["citations"]] == [1, 2] and a["claims_considered"] >= 2
    assert a["view_md"] == "I would check canonicals next." and a["follow_ups"] == ["Why?"]
    assert [x["claim_id"] for x in a["challenge"]["claims"]] == [a["citations"][1]["claim_id"]] and a["cost_usd"] == 0.0123
    job = conn.execute("SELECT * FROM research_job WHERE id = %s", (a["job_id"],)).fetchone()
    assert job["status"] == "completed" and job["usage"]["via"] == "api" and float(job["notional_cost_usd"]) == 0.0123
    assert job["output"]["shadow"]["cited"] == 2 and anthropic_api.month_spend(conn) == pytest.approx(0.0123)
    # A follow-up sends the conversation with the claim refs the earlier answer cited.
    b = anyio.run(ask_mod.answer, conn, "and why?", None, a["thread_id"])
    assert b["thread_id"] == a["thread_id"]
    h = seen[1]["history"][0]
    assert h["question"].startswith("Does a robots") and re.search(r"\[c[0-9a-f]{8}\]", h["answer"])
    assert h["view"] == "I would check canonicals next."


def test_a_new_conversation_is_named_by_its_first_answer(conn, ws, api_key, monkeypatch):
    claims_from_job(conn, ws)
    call, _ = _fake_call([
        lambda refs: _out(answer_md=f"Yes [{refs[0]}].", title='  "Robots noindex and product pages."  '),
        lambda refs: _out(answer_md=f"Because [{refs[0]}].", title="Something else entirely"),
    ])
    monkeypatch.setattr(ask_api, "call", call)
    q = "Does a robots noindex directive exclude a product page?"
    a = anyio.run(ask_mod.answer, conn, q)
    title = lambda: conn.execute("SELECT title FROM ask_thread WHERE id = %s", (a["thread_id"],)).fetchone()["title"]  # noqa: E731
    assert title() == "Robots noindex and product pages"
    anyio.run(ask_mod.answer, conn, "and why?", None, a["thread_id"])
    assert title() == "Robots noindex and product pages"  # a follow-up doesn't rename it
    assert ask_api.short_title("x") == "" and ask_api.short_title(None) == ""
    assert len(ask_api.short_title("word " * 40)) <= 80


def test_what_is_still_open_is_carried_from_answer_to_answer(conn, ws, api_key, monkeypatch):
    claims_from_job(conn, ws)
    call, seen = _fake_call([
        lambda refs: _out(answer_md=f"Partly [{refs[0]}].", answerable="partly", missing=["canonical tags"],
                          open=[{"what": "Canonical tags", "research": "How do canonical tags interact with noindex?"},
                                {"what": "canonical tags", "research": "duplicate"}, {"what": " ", "research": "x"}]),
        lambda refs: _out(answer_md=f"Yes [{refs[0]}].", open=[]),
    ])
    monkeypatch.setattr(ask_api, "call", call)
    a = anyio.run(ask_mod.answer, conn, "Does a robots noindex directive exclude a product page?")
    assert a["open"] == [{"what": "Canonical tags", "research": "How do canonical tags interact with noindex?"}]
    b = anyio.run(ask_mod.answer, conn, "and canonicals?", None, a["thread_id"])
    assert seen[1]["history"][-1]["open"] == ["Canonical tags"] and b["open"] == []
    msgs = ask_api._history_messages(seen[1]["history"])
    assert msgs[-1]["content"].endswith("Still open:\n- Canonical tags")
    # answers from before the list existed: every gap so far stands in for it
    legacy = conn.execute("SELECT id, output FROM research_job WHERE id = %s", (a["job_id"],)).fetchone()
    out = {k: v for k, v in legacy["output"].items() if k != "open"}
    conn.execute("UPDATE research_job SET output = %s WHERE id = %s", (Jsonb(out), a["job_id"]))
    call2, seen2 = _fake_call([lambda refs: _out(answer_md=f"Ok [{refs[0]}].")])
    monkeypatch.setattr(ask_api, "call", call2)
    anyio.run(ask_mod.answer, conn, "anything else?", None, a["thread_id"])
    assert seen2[0]["history"][0]["open"] == ["canonical tags"]


def test_api_failure_marks_the_job_failed(conn, ws, api_key, monkeypatch):
    claims_from_job(conn, ws)

    async def broken(*a, **kw):
        raise GateError("The Claude API is rate limited right now; try again in a minute.")
    monkeypatch.setattr(ask_api, "call", broken)
    with pytest.raises(GateError, match="rate limited"):
        anyio.run(ask_mod.answer, conn, "Does a robots noindex directive exclude a product page?")
    assert conn.execute("SELECT status FROM research_job WHERE kind = 'ask'").fetchone()["status"] == "failed"


# --------------------------------------------------------------------------- search-first (Focused) mode

def test_search_index_refreshes_only_what_changed_and_ranks(conn, ws):
    from intelligence.services import search
    _, accepted = claims_from_job(conn, ws)
    first = search.refresh(conn)
    assert first["embedded"] == first["units"] >= 2 and first["removed"] == 0
    assert search.refresh(conn)["embedded"] == 0
    cid = accepted[0]["claim_id"]
    conn.execute("""INSERT INTO claim_version (claim_id, version, statement, status)
                    SELECT claim_id, version + 1, 'A noindex robots directive keeps a product page out of search.',
                           status FROM claim_version WHERE claim_id = %s ORDER BY version DESC LIMIT 1""", (cid,))
    assert search.refresh(conn)["embedded"] == 1
    r = search.rank(conn, "does noindex keep a product page out of search")
    assert r["claims"][0][0] == str(cid) and r["lists"]["claim_vector"] >= 2


def _resp(content, stop="end_turn"):
    from types import SimpleNamespace as NS
    usage = NS(input_tokens=100, cache_creation_input_tokens=0, cache_read_input_tokens=0, output_tokens=10)
    return NS(content=content, stop_reason=stop, usage=usage, model="claude-opus-5-5")


def _text(obj):
    import json
    from types import SimpleNamespace as NS
    return NS(type="text", text=json.dumps(obj))


def _tool_use(name, inp, i="t1"):
    from types import SimpleNamespace as NS
    return NS(type="tool_use", id=i, name=name, input=inp)


def _sent_text(kwargs):
    parts = []
    for m in kwargs["messages"]:
        for b in m["content"] if isinstance(m["content"], list) else [{"text": m["content"]}]:
            parts.append(b.get("text") or b.get("content") or "" if isinstance(b, dict) else "")
    return "\n".join(parts)


def test_focused_answer_explores_then_cites_only_what_it_was_shown(conn, ws, api_key, monkeypatch):
    claims_from_job(conn, ws)
    monkeypatch.setenv("INTELLIGENCE_ASK_MODE", "focused")
    sent = []

    async def create(**kw):
        sent.append({**kw, "messages": [dict(m) for m in kw["messages"]], "cache": [
            bool(isinstance(m["content"], list) and isinstance(m["content"][-1], dict)
                 and m["content"][-1].get("cache_control")) for m in kw["messages"]]})
        if len(sent) == 1:
            assert "<map>" in kw["system"][1]["text"] and "<context>" in _sent_text(kw)
            return _resp([_tool_use("search_knowledge", {"queries": ["rich results offers"]})], "tool_use")
        refs = re.findall(r"\[(c[0-9a-f]{8})\]", _sent_text(kw))
        return _resp([_text(_out(answer_md=f"Offers matter [{refs[-1]}]. Made up [c0badbad0].", pages=[]))])
    monkeypatch.setattr(ask_api, "_create", create)
    a = anyio.run(ask_mod.answer, conn, "What do product rich results need?")
    assert a["mode"] == "focused" and a["answer_md"] == "Offers matter [1]. Made up."
    assert len(sent) == 2 and sent[0]["tool_choice"] == {"type": "auto"}
    # Explore rounds cache up to the newest message; the first round caches only the map.
    assert sent[0]["cache"] == [False] and sent[1]["cache"] == [False, False, True] and "tool_result" in str(sent[1]["messages"][-1]["content"])
    job = conn.execute("SELECT * FROM research_job WHERE id = %s", (a["job_id"],)).fetchone()
    assert job["usage"]["calls"] == 2 and job["usage"]["input_tokens"] == 200
    sh = job["output"]["shadow"]
    assert sh["mode"] == "focused" and sh["cited"] == 1 and sh["found"] + sh["from_tools"] == 1
    assert sh["tools"] == [{"tool": "search_knowledge", "input": {"queries": ["rich results offers"]}, "label": "searched “rich results offers”"}]
    assert a["explored"] == ["searched “rich results offers”"]


def test_focused_answer_stops_exploring_after_three_rounds(conn, ws, api_key, monkeypatch):
    claims_from_job(conn, ws)
    monkeypatch.setenv("INTELLIGENCE_ASK_MODE", "focused")
    choices = []

    async def create(**kw):
        choices.append(kw["tool_choice"]["type"])
        if kw["tool_choice"]["type"] == "none":
            return _resp([_text(_out(answer_md="Not covered.", answerable="no"))])
        return _resp([_tool_use("read_page", {"page": "pnotapage"}, f"t{len(choices)}")], "tool_use")
    monkeypatch.setattr(ask_api, "_create", create)
    a = anyio.run(ask_mod.answer, conn, "Something the knowledge does not have?")
    assert choices == ["auto", "auto", "auto", "none"] and a["answer_md"] == "Not covered."


def test_auto_mode_switches_to_focused_when_the_encyclopedia_outgrows_the_prompt(monkeypatch):
    monkeypatch.delenv("INTELLIGENCE_ASK_MODE", raising=False)
    monkeypatch.setenv("INTELLIGENCE_ASK_WHOLE_MAX_TOKENS", "100")
    assert ask_api.pick_mode("x" * 200) == "whole" and ask_api.pick_mode("x" * 400) == "focused"
    monkeypatch.setenv("INTELLIGENCE_ASK_MODE", "whole")
    assert ask_api.pick_mode("x" * 400) == "whole"


def test_effort_is_chosen_per_question_and_redo_drops_the_weaker_answer(conn, ws, api_key, monkeypatch):
    claims_from_job(conn, ws)
    call, seen = _fake_call([lambda refs: _out(answer_md=f"First [{refs[0]}]."),
                             lambda refs: _out(answer_md=f"Better [{refs[0]}]."),
                             lambda refs: _out(answer_md="Next.")])
    monkeypatch.setattr(ask_api, "call", call)
    with pytest.raises(GateError, match="effort must be"):
        anyio.run(ask_mod.answer, conn, "Does noindex exclude a page?", None, None, "extreme")
    a = anyio.run(ask_mod.answer, conn, "Does noindex exclude a page?")
    assert a["effort"] == "low" and seen[0]["effort"] == "low"
    b = anyio.run(ask_mod.answer, conn, "Does noindex exclude a page?", None, a["thread_id"], "high", a["job_id"])
    assert b["effort"] == "high" and b["redo_of"] == str(a["job_id"]) and seen[1]["history"] == []
    anyio.run(ask_mod.answer, conn, "and why?", None, a["thread_id"], "medium")
    assert [h["answer"] for h in seen[2]["history"]] == [seen[2]["history"][0]["answer"]]
    assert seen[2]["history"][0]["answer"].startswith("Better")


def test_page_order_puts_the_family_of_the_best_match_next_to_it():
    from types import SimpleNamespace as NS
    k = NS(by_id={x: {"parent_id": p} for x, p in
                  [("hub", None), ("a", "hub"), ("b", "hub"), ("c", "hub"), ("far", None), ("weak", None),
                   ("a1", "a")]},
           children={"hub": ["a", "b", "c"], "a": ["a1"]})
    ranked = [("a", 1.0), ("far", 0.6), ("weak", 0.3), ("noise", 0.9), ("tiny", 0.1)]
    order = ask_api.page_order(k, ranked)
    assert order == ["a", "far", "hub", "b", "c", "a1", "weak"]


def test_focused_rounds_grow_with_effort(conn, ws, api_key, monkeypatch):
    claims_from_job(conn, ws)
    monkeypatch.setenv("INTELLIGENCE_ASK_MODE", "focused")
    seen = []

    async def create(**kw):
        seen.append((kw["tool_choice"]["type"], kw["output_config"]["effort"], kw["max_tokens"]))
        if kw["tool_choice"]["type"] == "none":
            return _resp([_text(_out(answer_md="Not covered.", answerable="no"))])
        return _resp([_tool_use("search_knowledge", {"queries": ["x"]}, f"t{len(seen)}")], "tool_use")
    monkeypatch.setattr(ask_api, "_create", create)
    anyio.run(ask_mod.answer, conn, "Something else entirely?", None, None, "high")
    assert [c for c, _, _ in seen] == ["auto"] * 5 + ["none"] and {(e, m) for _, e, m in seen} == {("high", 32000)}
    assert "never state" in ask_api.FOCUSED_INSTRUCTIONS and "Related pages not shown" in ask_api.FOCUSED_INSTRUCTIONS


def test_grouped_citations_resolve_like_single_ones():
    refs = {"c11111111": {"claim_id": "1", "statement": "a", "workspace_id": "w"},
            "c22222222": {"claim_id": "2", "statement": "b", "workspace_id": "w"}}
    got = ask_api.resolve(_out(answer_md="Depth matters less [c11111111, c22222222]. Again [c22222222; c99999999].",
                               view_md="Mine [c11111111,c22222222]."), {"refs": refs, "pages": {}})
    assert got["answer_md"] == "Depth matters less [1] [2]. Again [2]." and got["view_md"] == "Mine."
    assert [c["claim_id"] for c in got["cited_claims"]] == ["1", "2"]
