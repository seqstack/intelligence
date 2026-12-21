"""Normalize Claude Agent SDK messages into stable application events.

Unknown message types become ``runtime.unknown`` events instead of raising, so
a CLI upgrade cannot break the UI. Thinking blocks are never recorded (design:
log actions and concise rationales, not hidden reasoning). Tool inputs and
outputs are truncated: a result keeps its size and its first few hundred characters.
"""

from __future__ import annotations

import dataclasses
import json
import time
from dataclasses import dataclass
from typing import Any

from claude_agent_sdk.types import (
    AssistantMessage,
    RateLimitEvent,
    ResultMessage,
    ServerToolResultBlock,
    ServerToolUseBlock,
    StreamEvent,
    SystemMessage,
    TaskNotificationMessage,
    TaskProgressMessage,
    TaskStartedMessage,
    TaskUpdatedMessage,
    TextBlock,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
)

MAIN = "main"
SUBAGENT_TOOLS = {"Agent", "Task"}


@dataclass
class RuntimeEvent:
    type: str
    job_id: str
    seq: int
    ts: float
    agent: str  # "main", or the tool_use_id of the Agent call that spawned the worker
    data: dict[str, Any]

    def to_json(self) -> str:
        return json.dumps(dataclasses.asdict(self), default=str)


def truncate(value: Any, limit: int = 400) -> str:
    text = value if isinstance(value, str) else json.dumps(value, default=str)
    return text if len(text) <= limit else f"{text[:limit]}…(+{len(text) - limit} chars)"


HEAD = 300  # how much of a tool's result is kept, so the console can show what came back


def _text(content: Any) -> str:
    """The readable text of a tool result: text blocks joined, anything else as JSON."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [b.get("text", "") if isinstance(b, dict) and b.get("type") == "text" else
                 (b if isinstance(b, str) else json.dumps(b, default=str)) for b in content]
        return "\n".join(p for p in parts if p)
    return json.dumps(content, default=str)


def head(content: Any, limit: int = HEAD) -> str | None:
    """The start of a tool result, whitespace folded, or None when there is nothing to show."""
    text = " ".join(_text(content).split())
    if not text:
        return None
    return text if len(text) <= limit else f"{text[:limit]}…"


def _size(content: Any) -> int:
    if content is None:
        return 0
    return len(content if isinstance(content, str) else json.dumps(content, default=str))


class EventNormalizer:
    """Stateful translator: one instance per job."""

    def __init__(self, job_id: str) -> None:
        self.job_id = job_id
        self.seq = 0
        # Agent tool_use_id -> task metadata, for attributing worker activity.
        self.workers: dict[str, dict[str, Any]] = {}

    def event(self, type_: str, agent: str = MAIN, **data: Any) -> RuntimeEvent:
        self.seq += 1
        return RuntimeEvent(type_, self.job_id, self.seq, time.time(), agent, data)

    def normalize(self, msg: Any) -> list[RuntimeEvent]:
        # Task* classes subclass SystemMessage: match them first.
        if isinstance(msg, RateLimitEvent):
            info = msg.rate_limit_info
            return [
                self.event(
                    "rate_limit.changed",
                    status=info.status,
                    rate_limit_type=info.rate_limit_type,
                    utilization=info.utilization,
                    resets_at=info.resets_at,
                    overage_status=info.overage_status,
                    overage_disabled_reason=info.overage_disabled_reason,
                )
            ]
        if isinstance(msg, TaskStartedMessage):
            agent = msg.tool_use_id or MAIN
            self.workers.setdefault(agent, {}).update(
                task_id=msg.task_id, description=msg.description, task_type=msg.task_type
            )
            return [
                self.event(
                    "task.started",
                    agent,
                    task_id=msg.task_id,
                    description=msg.description,
                    task_type=msg.task_type,
                )
            ]
        if isinstance(msg, TaskProgressMessage):
            return [
                self.event(
                    "task.progress",
                    msg.tool_use_id or MAIN,
                    task_id=msg.task_id,
                    usage=msg.usage,
                    last_tool_name=msg.last_tool_name,
                )
            ]
        if isinstance(msg, TaskNotificationMessage):
            return [
                self.event(
                    "task.completed",
                    msg.tool_use_id or MAIN,
                    task_id=msg.task_id,
                    status=msg.status,
                    usage=msg.usage,
                    summary=truncate(msg.summary, 600),
                )
            ]
        if isinstance(msg, TaskUpdatedMessage):
            return [
                self.event("task.updated", task_id=msg.task_id, status=msg.status, patch=msg.patch)
            ]
        if isinstance(msg, SystemMessage):
            if msg.subtype == "init":
                d = msg.data
                return [
                    self.event(
                        "job.started",
                        session_id=d.get("session_id"),
                        model=d.get("model"),
                        cli_version=d.get("claude_code_version"),
                        api_key_source=d.get("apiKeySource"),
                        permission_mode=d.get("permissionMode"),
                        tools=d.get("tools"),
                        agents=d.get("agents"),
                        mcp_servers=d.get("mcp_servers"),
                        skills=d.get("skills"),
                        plugins=d.get("plugins"),
                    )
                ]
            return [self.event("runtime.system", subtype=msg.subtype, data=truncate(msg.data, 600))]
        if isinstance(msg, AssistantMessage):
            agent = msg.parent_tool_use_id or MAIN
            out: list[RuntimeEvent] = []
            if msg.error:
                out.append(self.event("agent.error", agent, error=msg.error))
            for block in msg.content:
                if isinstance(block, TextBlock) and block.text.strip():
                    out.append(self.event("agent.text", agent, text=truncate(block.text, 2000)))
                elif isinstance(block, ToolUseBlock):
                    out.append(
                        self.event(
                            "tool.started",
                            agent,
                            tool=block.name,
                            tool_use_id=block.id,
                            input=truncate(block.input),
                        )
                    )
                    if block.name in SUBAGENT_TOOLS:
                        self.workers.setdefault(block.id, {}).update(
                            subagent_type=block.input.get("subagent_type"),
                            description=block.input.get("description"),
                        )
                        out.append(
                            self.event(
                                "agent.spawned",
                                block.id,
                                subagent_type=block.input.get("subagent_type"),
                                description=block.input.get("description"),
                                parent=agent,
                            )
                        )
                elif isinstance(block, ServerToolUseBlock):
                    out.append(
                        self.event(
                            "tool.started",
                            agent,
                            tool=block.name,
                            tool_use_id=block.id,
                            server=True,
                            input=truncate(block.input),
                        )
                    )
                elif isinstance(block, ServerToolResultBlock):
                    out.append(
                        self.event(
                            "tool.completed",
                            agent,
                            tool_use_id=block.tool_use_id,
                            server=True,
                            size=_size(block.content),
                            head=head(block.content),
                        )
                    )
                # ThinkingBlock intentionally dropped.
            return out
        if isinstance(msg, UserMessage):
            agent = msg.parent_tool_use_id or MAIN
            out = []
            if isinstance(msg.content, list):
                for block in msg.content:
                    if isinstance(block, ToolResultBlock):
                        out.append(
                            self.event(
                                "tool.completed",
                                agent,
                                tool_use_id=block.tool_use_id,
                                is_error=bool(block.is_error),
                                size=_size(block.content),
                                preview=truncate(block.content, 300) if block.is_error else None,
                                head=None if block.is_error else head(block.content),
                            )
                        )
            return out
        if isinstance(msg, ResultMessage):
            ok = not msg.is_error and msg.subtype == "success"
            return [
                self.event(
                    "job.completed" if ok else "job.failed",
                    subtype=msg.subtype,
                    is_error=msg.is_error,
                    terminal_reason=msg.terminal_reason,
                    stop_reason=msg.stop_reason,
                    num_turns=msg.num_turns,
                    duration_ms=msg.duration_ms,
                    duration_api_ms=msg.duration_api_ms,
                    session_id=msg.session_id,
                    notional_cost_usd=msg.total_cost_usd,
                    usage=msg.usage,
                    model_usage=msg.model_usage,
                    permission_denials=msg.permission_denials,
                    errors=msg.errors,
                    api_error_status=msg.api_error_status,
                )
            ]
        if isinstance(msg, StreamEvent):
            return []  # partial messages are not durable events
        return [self.event("runtime.unknown", message_type=type(msg).__name__)]
