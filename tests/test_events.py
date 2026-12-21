from claude_agent_sdk.types import (
    AssistantMessage,
    RateLimitEvent,
    RateLimitInfo,
    ResultMessage,
    SystemMessage,
    TaskStartedMessage,
    TextBlock,
    ThinkingBlock,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
)

from intelligence.runtime.events import MAIN, EventNormalizer


def test_init_and_result():
    n = EventNormalizer("j1")
    [ev] = n.normalize(SystemMessage("init", {"session_id": "s1", "model": "m", "claude_code_version": "2"}))
    assert ev.type == "job.started" and ev.data["session_id"] == "s1"
    [ev] = n.normalize(ResultMessage("success", 10, 5, False, 1, "s1", total_cost_usd=0.01))
    assert ev.type == "job.completed" and ev.data["notional_cost_usd"] == 0.01


def test_worker_attribution_and_thinking_dropped():
    n = EventNormalizer("j1")
    evs = n.normalize(AssistantMessage(
        [ThinkingBlock("secret", "sig"),
         ToolUseBlock("tu1", "Agent", {"subagent_type": "web_researcher", "description": "a"})],
        model="m"))
    assert [e.type for e in evs] == ["tool.started", "agent.spawned"]
    assert all("secret" not in e.to_json() for e in evs)
    evs = n.normalize(AssistantMessage([ToolUseBlock("tu2", "WebSearch", {"query": "q"})], model="m",
                                       parent_tool_use_id="tu1"))
    assert evs[0].agent == "tu1"
    evs = n.normalize(UserMessage([ToolResultBlock("tu2", "x" * 10, False)], parent_tool_use_id="tu1"))
    assert evs[0].type == "tool.completed" and evs[0].agent == "tu1" and evs[0].data["size"] == 10


def test_task_started_before_generic_system():
    n = EventNormalizer("j1")
    msg = TaskStartedMessage("task_started", {}, task_id="t1", description="d", uuid="u", session_id="s",
                             tool_use_id="tu1")
    [ev] = n.normalize(msg)
    assert ev.type == "task.started" and ev.agent == "tu1"


def test_rate_limit_event():
    n = EventNormalizer("j1")
    [ev] = n.normalize(RateLimitEvent(RateLimitInfo("allowed_warning", utilization=0.9), "u", "s"))
    assert ev.type == "rate_limit.changed" and ev.data["utilization"] == 0.9


def test_unknown_message_does_not_raise():
    n = EventNormalizer("j1")
    [ev] = n.normalize(object())
    assert ev.type == "runtime.unknown" and ev.agent == MAIN


def test_text_truncated():
    n = EventNormalizer("j1")
    [ev] = n.normalize(AssistantMessage([TextBlock("y" * 5000)], model="m"))
    assert len(ev.data["text"]) < 2100


def test_a_result_keeps_its_first_lines():
    n = EventNormalizer("j1")
    text = "Title: Acceleration and self-concept.   Results:\n" + "word " * 200
    [ev] = n.normalize(UserMessage([ToolResultBlock("tu2", [{"type": "text", "text": text}], False)]))
    assert ev.data["head"].startswith("Title: Acceleration and self-concept. Results: word")
    assert ev.data["head"].endswith("…") and len(ev.data["head"]) == 301
    [bad] = n.normalize(UserMessage([ToolResultBlock("tu3", "denied", True)]))
    assert bad.data["head"] is None and bad.data["preview"] == "denied"
