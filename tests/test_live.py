"""Live view: stream deltas fold into a readable, throttled snapshot."""

from intelligence.db import repo
from intelligence.runtime.live import LiveView, readable_json
from intelligence.services import trail
from tests.test_autopublish import _job_with_findings
from tests.test_services import ws  # noqa: F401  (fixture)


def test_readable_json_reads_unfinished_structured_output():
    partial = '{"title": "Oxidation", "body_md": "## What happens\\nOxygen reacts with ethan'
    assert readable_json(partial) == "Oxidation\n\n## What happens\nOxygen reacts with ethan"
    assert readable_json('{"level": "core", "id": "x"}') == ""


def test_live_view_throttles_and_describes_tools():
    now = [0.0]
    out = []
    v = LiveView("topic_article", out.append, every_s=1.0, clock=lambda: now[0])
    v.feed("main", {"type": "content_block_start", "content_block": {"type": "text"}})
    v.feed("main", {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "Reading the claims "}})
    assert len(out) == 0  # inside the throttle window
    now[0] = 1.5
    v.feed("main", {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "now."}})
    assert out[-1]["text"] == "Reading the claims now." and out[-1]["words"] == 4 and out[-1]["doing"] == "writing"
    now[0] = 3.0
    v.feed("tool_1", {"type": "content_block_start", "content_block": {"type": "tool_use", "name": "WebFetch"}})
    v.feed("tool_1", {"type": "content_block_delta",
                      "delta": {"type": "input_json_delta", "partial_json": '{"prompt": "Quote the rule'}})
    v.flush(force=True)
    assert out[-1]["agent"] == "tool_1" and out[-1]["doing"].startswith("reading a page: Quote the rule")
    now[0] = 5.0
    v.feed("main", {"type": "content_block_start", "content_block": {"type": "tool_use", "name": "StructuredOutput"}})
    v.feed("main", {"type": "content_block_delta",
                    "delta": {"type": "input_json_delta", "partial_json": '{"answer_md": "Yes. It does'}})
    v.flush(force=True)
    assert out[-1]["text"] == "Yes. It does" and out[-1]["stage"] == "topic_article"


def test_a_running_check_says_how_far_it_is(conn, ws):  # noqa: F811
    parent, ids = _job_with_findings(conn, ws, [("Held.", {"verdict": "supported"}, True), ("Out.", {"verdict": "contradicted"}, True),
                                                ("Waiting.", None, True), ("Twin.", None, True)])
    conn.execute("UPDATE finding SET duplicate_of = %s WHERE id = %s", (ids[0], ids[3]))
    check = repo.enqueue_job(conn, ws, "check", kind="verification", parent_job_id=parent, input={"parent_job_id": str(parent)})
    conn.execute("UPDATE research_job SET status = 'running', started_at = now() WHERE id = ANY(%s)", ([parent, check],))
    by_id = {j["id"]: j for j in trail.running(conn)}
    # Near-duplicates are not checked, so they do not count.
    assert by_id[check]["progress"] == {"done": 2, "total": 3}
    assert "progress" not in by_id[parent]


def test_helpers_writing_at_once_keep_their_own_text():
    now = [0.0]
    out = []
    v = LiveView("research", out.append, every_s=0.0, clock=lambda: now[0])
    v.feed("main", {"type": "content_block_start", "content_block": {"type": "tool_use", "name": "Agent"}})
    now[0] = 1.0
    v.feed("toolu_a", {"type": "content_block_start", "content_block": {"type": "text"}})
    v.feed("toolu_b", {"type": "content_block_start", "content_block": {"type": "tool_use", "name": "WebSearch"}})
    v.feed("toolu_a", {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "Alpha one "}})
    v.feed("toolu_b", {"type": "content_block_delta",
                       "delta": {"type": "input_json_delta", "partial_json": '{"query": "beta query'}})
    now[0] = 4.0
    v.feed("toolu_a", {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "alpha two."}})
    snap = out[-1]
    by = {a["id"]: a for a in snap["agents"]}
    assert by["toolu_a"]["text"] == "Alpha one alpha two." and by["toolu_a"]["doing"] == "writing"
    assert by["toolu_b"]["text"] == "" and by["toolu_b"]["doing"] == "searching the web: beta query"
    assert by["main"]["doing"] == "starting a helper" and by["main"]["for_s"] == 4.0
    assert by["toolu_a"]["for_s"] == 3.0 and by["toolu_a"]["words"] == 4
    assert snap["agents"][0]["id"] == "toolu_a"  # most recently active first
    # The top level still describes the agent that was active last, as before.
    assert snap["agent"] == "toolu_a" and snap["text"] == "Alpha one alpha two." and snap["words"] == 4
