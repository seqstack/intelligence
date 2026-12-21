"""Run one research job on Claude Code through the Claude Agent SDK.

Defaults are fail-closed and isolated (design §9.1-9.2):
* ``permission_mode="dontAsk"``: any tool not explicitly allowed is denied.
* ``setting_sources=[]`` and ``strict_mcp_config=True``: the user's own
  settings, hooks, plugins, CLAUDE.md files and MCP servers are not loaded.
* Auto-memory disabled; each job runs in its own workspace directory.
* An explicit, pinned CLI binary (not the SDK's bundled copy).

Rate limits: every RateLimitEvent goes through the RateLimitMonitor. A HALT
decision interrupts the job; preflight refuses jobs while blocked/throttled.
"""

from __future__ import annotations

import os
import subprocess
import time
import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import anyio
from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKClient
from claude_agent_sdk.types import (
    TERMINAL_TASK_STATUSES,
    AgentDefinition,
    HookMatcher,
    AssistantMessage,
    RateLimitEvent,
    ResultMessage,
    StreamEvent,
    TaskNotificationMessage,
    TaskStartedMessage,
    TaskUpdatedMessage,
    TextBlock,
    UserMessage,
)

from .events import EventNormalizer, RuntimeEvent
from .ratelimit import Decision, RateLimitMonitor

CLI_PATH = Path(os.environ.get("INTELLIGENCE_CLAUDE_CLI", "~/.local/bin/claude")).expanduser()
CLIENT_APP = "intelligence/0.0.1"
# Pinned by the owner (2026-12-08) so runs are reproducible and comparable.
DEFAULT_MODEL = "claude-opus-5-5"

ISOLATION_ENV = {
    "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
}

# Phase 0 finding (c2): in dontAsk mode the CLI still auto-approves commands it
# considers read-only (e.g. `echo` via Bash). The allowlist is therefore also
# enforced in a PreToolUse hook, which sees every call, including subagents'.
# Agent is needed by the lead to delegate; workers' own tools must be listed.
ALWAYS_PERMITTED: set[str] = set()

NOTE_EVERY_S = 1.0  # how often a running session looks for new notes
NOTE_GRACE_S = 60.0  # how long a finished turn waits for a note it was sent to be picked up


class Notes(Protocol):
    """Messages the owner adds while a session runs (services/notes.py)."""

    def new(self) -> list[tuple[str, str]]: ...
    def started(self) -> list[str]: ...
    def read(self, note_id: str) -> None: ...


@dataclass
class RuntimeProfile:
    """A job profile: which tools, workers and limits a job may use."""

    name: str
    tools: list[str] = field(default_factory=list)
    allowed_tools: list[str] = field(default_factory=list)
    max_turns: int | None = 10
    max_budget_usd: float | None = 1.0
    effort: str | None = None
    model: str | None = None
    agents: dict[str, AgentDefinition] | None = None
    mcp_servers: dict[str, Any] = field(default_factory=dict)
    output_format: dict[str, Any] | None = None
    system_prompt: str | None = None
    resume: str | None = None
    env: dict[str, str] = field(default_factory=dict)
    multi_agent: bool = False
    # Wall-clock ceiling; the job is interrupted when exceeded.
    timeout_s: float = 900


@dataclass
class JobOutcome:
    job_id: str
    profile: str
    session_id: str | None = None
    result: ResultMessage | None = None
    events: list[RuntimeEvent] = field(default_factory=list)
    refused: str | None = None  # preflight refusal
    halted_reason: str | None = None  # rate-limit halt
    cancelled: bool = False
    cancel_latency_s: float | None = None
    timed_out: bool = False
    wall_s: float = 0.0
    stderr_tail: list[str] = field(default_factory=list)
    process_left: bool | None = None
    job_pids: list[int] = field(default_factory=list)
    hook_attribution: dict[str, dict[str, Any]] = field(default_factory=dict)
    hook_denials: list[dict[str, Any]] = field(default_factory=list)
    results: list[ResultMessage] = field(default_factory=list)  # one per turn
    final_text: str = ""  # last full (untruncated) text from the lead
    finished_texts: list[str] = field(default_factory=list)  # what it had ended with each time a note made it go on

    def events_of(self, type_: str) -> list[RuntimeEvent]:
        return [e for e in self.events if e.type == type_]


def build_options(
    profile: RuntimeProfile,
    workspace: Path,
    job_id: str,
    stderr: Callable[[str], None],
    hooks: dict | None,
    partial: bool = False,
    receipts: bool = False,
) -> ClaudeAgentOptions:
    # Sessions run on the subscription login: never let an API key or Console sign-in reach the CLI.
    from intelligence.runtime.anthropic_api import SUBSCRIPTION_UNSAFE_ENV, scrub_subscription_env
    scrub_subscription_env()
    profile_env = {k: v for k, v in profile.env.items() if k not in SUBSCRIPTION_UNSAFE_ENV}
    return ClaudeAgentOptions(
        cli_path=str(CLI_PATH),
        cwd=str(workspace),
        tools=profile.tools,
        allowed_tools=profile.allowed_tools,
        permission_mode="dontAsk",
        setting_sources=[],
        skills=[],  # c1 finding: setting_sources=[] alone still lists user/bundled skills
        strict_mcp_config=True,
        mcp_servers=profile.mcp_servers,
        max_turns=profile.max_turns,
        max_budget_usd=profile.max_budget_usd,
        effort=profile.effort,  # type: ignore[arg-type]
        model=profile.model or DEFAULT_MODEL,
        agents=profile.agents,
        output_format=profile.output_format,
        system_prompt=profile.system_prompt,
        resume=profile.resume,
        env={**ISOLATION_ENV, "INTELLIGENCE_JOB_ID": job_id, **profile_env},
        client_app=CLIENT_APP,
        stderr=stderr,
        hooks=hooks,
        include_partial_messages=partial,
        # The CLI repeats each message when the model gets it: that is how we know a note was read.
        extra_args={"replay-user-messages": None} if receipts else {},
    )


async def run_job(
    prompt: str,
    profile: RuntimeProfile,
    *,
    workspace_root: Path,
    monitor: RateLimitMonitor,
    sink: Callable[[RuntimeEvent], None] | None = None,
    cancel_after_s: float | None = None,
    cancel_after_first_task_s: float | None = None,
    cancel_event: anyio.Event | None = None,
    job_id: str | None = None,
    live: Callable[[str, dict[str, Any]], None] | None = None,
    notes: Notes | None = None,
) -> JobOutcome:
    """Run one session. ``live``, when given, receives raw stream deltas (agent, event) as the model
    writes; they are a throttled view for the UI, never durable events. ``notes`` are handed to the model
    between its steps, and the session does not end while one is still on its way."""
    job_id = job_id or f"job-{uuid.uuid4().hex[:10]}"
    outcome = JobOutcome(job_id=job_id, profile=profile.name)
    norm = EventNormalizer(job_id)

    def emit(ev: RuntimeEvent) -> None:
        outcome.events.append(ev)
        if sink:
            sink(ev)

    ok, reason = monitor.preflight(multi_agent=profile.multi_agent)
    if not ok:
        outcome.refused = reason
        emit(norm.event("job.refused", reason=reason))
        return outcome

    workspace = workspace_root / job_id
    workspace.mkdir(parents=True, exist_ok=True)

    stderr_lines: list[str] = []

    permitted = set(profile.allowed_tools) | ALWAYS_PERMITTED
    if profile.output_format:
        # Phase 0 finding (c4): structured output is delivered through the
        # CLI's internal StructuredOutput tool, which the hook must let through.
        permitted.add("StructuredOutput")

    # PreToolUse sees every tool call, including subagents' (agent_id is set
    # only inside a subagent). It records attribution and enforces the
    # allowlist. Returning {} for permitted tools expresses no opinion, so the
    # CLI's own fail-closed rules still apply on top.
    async def on_pre_tool(inp: dict, tool_use_id: str | None, _ctx: Any) -> dict:
        name = inp.get("tool_name")
        outcome.hook_attribution[tool_use_id or f"anon-{len(outcome.hook_attribution)}"] = {
            "tool": name,
            "agent_id": inp.get("agent_id"),
            "agent_type": inp.get("agent_type"),
        }
        if name in permitted:
            return {}
        outcome.hook_denials.append({"tool": name, "agent_id": inp.get("agent_id")})
        emit(norm.event("tool.denied", inp.get("agent_id") or "main", tool=name, by="hook"))
        return {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": f"{name} is not permitted for this job profile.",
            }
        }

    async def on_subagent(inp: dict, _tid: str | None, _ctx: Any) -> dict:
        emit(
            norm.event(
                "hook." + inp.get("hook_event_name", "Subagent"),
                agent_id=inp.get("agent_id"),
                agent_type=inp.get("agent_type"),
            )
        )
        return {}

    hooks = {
        # on_failure="block": if the enforcement hook errors, the call is blocked.
        "PreToolUse": [HookMatcher(matcher=None, hooks=[on_pre_tool], on_failure="block")],
        "SubagentStart": [HookMatcher(matcher=None, hooks=[on_subagent])],
        "SubagentStop": [HookMatcher(matcher=None, hooks=[on_subagent])],
    }
    options = build_options(profile, workspace, job_id, stderr_lines.append, hooks, partial=live is not None,
                            receipts=notes is not None)

    t0 = time.monotonic()
    cancel_requested_at: float | None = None

    # Workers can run as background tasks: the lead's turn may end (a
    # ResultMessage) while they are still working, and their completion arrives
    # later as a new turn. The job is done only when a turn ends with no task
    # still active.
    active_tasks: set[str] = set()
    # Process tree of this job: our descendants that appeared after connect.
    # (Assumes one job per Python process at a time, as in Phase 0; the Phase 1
    # worker will take the CLI pid from the transport instead.)
    before = descendants()
    job_pids: set[int] = set()

    async with ClaudeSDKClient(options=options) as client:
        job_pids |= descendants() - before

        async def interrupt(why: str) -> None:
            nonlocal cancel_requested_at
            if cancel_requested_at is None:
                cancel_requested_at = time.monotonic()
                emit(norm.event("job.cancel_requested", reason=why, active_tasks=sorted(active_tasks)))
                for task_id in list(active_tasks):
                    try:
                        await client.stop_task(task_id)
                    except Exception as e:  # keep cancelling the rest
                        emit(norm.event("task.stop_failed", task_id=task_id, error=repr(e)))
                await client.interrupt()

        async def cancel_later(delay: float, why: str) -> None:
            await anyio.sleep(delay)
            await interrupt(why)

        # Notes handed to the model that it has not read yet.
        on_the_way: set[str] = set()
        idle_since: float | None = None  # the turn is over and only a note keeps the session open

        async def hand_over() -> None:
            async def message(note_id: str, text: str) -> AsyncIterator[dict[str, Any]]:
                yield {"type": "user", "uuid": note_id, "parent_tool_use_id": None,
                       "message": {"role": "user", "content": text}}

            try:
                for note_id, text in notes.new() if notes else []:
                    await client.query(message(note_id, text))
                    on_the_way.add(note_id)
            except Exception as e:  # a note must never break the run
                emit(norm.event("note.failed", error=repr(e)))

        listening = anyio.CancelScope()

        async def carry_notes() -> None:
            while cancel_requested_at is None:
                await anyio.sleep(NOTE_EVERY_S)
                await hand_over()
                if idle_since is not None and time.monotonic() - idle_since > NOTE_GRACE_S:
                    listening.cancel()
                    return

        await client.query(prompt)
        async with anyio.create_task_group() as tg:
            if cancel_after_s is not None:
                tg.start_soon(cancel_later, cancel_after_s, "user cancel (timer)")
            if cancel_event is not None:

                async def cancel_on_event() -> None:
                    await cancel_event.wait()
                    await interrupt("user cancel")

                tg.start_soon(cancel_on_event)
            if notes is not None:
                tg.start_soon(carry_notes)
            first_task_seen = False
            try:
                with anyio.fail_after(profile.timeout_s), listening:
                    async for msg in client.receive_messages():
                        if isinstance(msg, (StreamEvent, AssistantMessage, UserMessage)):
                            idle_since = None
                        if isinstance(msg, StreamEvent):
                            if live is not None:
                                try:
                                    live(msg.parent_tool_use_id or "main", msg.event)
                                except Exception:  # a live view must never break a job
                                    pass
                            continue
                        if isinstance(msg, TaskStartedMessage):
                            active_tasks.add(msg.task_id)
                            job_pids.update(descendants() - before)
                        elif isinstance(msg, TaskNotificationMessage):
                            if msg.status in TERMINAL_TASK_STATUSES:
                                active_tasks.discard(msg.task_id)
                        elif isinstance(msg, TaskUpdatedMessage):
                            if (msg.status or msg.patch.get("status")) in TERMINAL_TASK_STATUSES:
                                active_tasks.discard(msg.task_id)
                        for ev in norm.normalize(msg):
                            emit(ev)
                            if ev.type == "job.started":
                                outcome.session_id = ev.data.get("session_id")
                                for note_id in notes.started() if notes else []:
                                    emit(norm.event("note.read", note_id=note_id, with_request=True))
                        if isinstance(msg, UserMessage) and notes is not None and msg.uuid in on_the_way:
                            on_the_way.discard(msg.uuid)
                            notes.read(msg.uuid)
                            emit(norm.event("note.read", note_id=msg.uuid))
                        if isinstance(msg, AssistantMessage) and msg.parent_tool_use_id is None:
                            text = "".join(b.text for b in msg.content if isinstance(b, TextBlock)).strip()
                            if text:
                                outcome.final_text = text
                        if isinstance(msg, RateLimitEvent):
                            decision, why = monitor.observe(msg.rate_limit_info)
                            emit(norm.event("rate_limit.decision", decision=decision.value, reason=why))
                            if decision is Decision.HALT:
                                outcome.halted_reason = why
                                await interrupt(f"rate limit: {why}")
                        if (
                            isinstance(msg, TaskStartedMessage)
                            and cancel_after_first_task_s is not None
                            and not first_task_seen
                        ):
                            first_task_seen = True
                            tg.start_soon(
                                cancel_later, cancel_after_first_task_s, "user cancel (after worker start)"
                            )
                        if isinstance(msg, ResultMessage):
                            outcome.results.append(msg)
                            outcome.result = msg
                            outcome.session_id = msg.session_id or outcome.session_id
                            if cancel_requested_at is not None or (msg.is_error and not active_tasks):
                                break
                            if not active_tasks:
                                await hand_over()  # one last look: it may have arrived during the final step
                                if not on_the_way:
                                    break
                                outcome.finished_texts.append(outcome.final_text)
                                idle_since = time.monotonic()
                                continue
                            emit(norm.event("job.waiting_for_workers", active_tasks=sorted(active_tasks)))
            except TimeoutError:
                outcome.timed_out = True
                emit(norm.event("job.timeout", timeout_s=profile.timeout_s))
                await interrupt("wall-clock timeout")
            tg.cancel_scope.cancel()

    outcome.wall_s = time.monotonic() - t0
    if cancel_requested_at is not None:
        outcome.cancelled = True
        outcome.cancel_latency_s = time.monotonic() - cancel_requested_at
    outcome.stderr_tail = stderr_lines[-20:]
    outcome.job_pids = sorted(job_pids)
    outcome.process_left = any_alive(job_pids) if job_pids else None
    return outcome


def _process_table() -> dict[int, int]:
    ps = subprocess.Popen(["ps", "-ax", "-o", "pid=,ppid="], stdout=subprocess.PIPE, text=True)
    stdout, _ = ps.communicate()
    table = {}
    for line in stdout.splitlines():
        parts = line.split()
        if len(parts) == 2:
            table[int(parts[0])] = int(parts[1])
    table.pop(ps.pid, None)  # the ps process itself
    return table


def descendants(root: int | None = None) -> set[int]:
    """All live descendant pids of ``root`` (default: this process)."""
    root = os.getpid() if root is None else root
    table = _process_table()
    children: dict[int, list[int]] = {}
    for pid, ppid in table.items():
        children.setdefault(ppid, []).append(pid)
    out, stack = set(), [root]
    while stack:
        for c in children.get(stack.pop(), []):
            if c not in out:
                out.add(c)
                stack.append(c)
    out.discard(os.getpid())
    return out


def any_alive(pids: set[int], wait_s: float = 3.0) -> bool:
    deadline = time.monotonic() + wait_s
    while True:
        alive = bool(pids & set(_process_table()))
        if not alive or time.monotonic() > deadline:
            return alive
        time.sleep(0.25)
