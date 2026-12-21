"""Shared machinery for job handlers.

A job may run several Claude Code sessions (evaluation runs dozens). The
context numbers events continuously across sessions, accumulates cost, and
turns runtime outcomes into one policy for every job kind:

* refused/halted by rate limits -> Interrupted('paused', run_after = reset time)
* cancelled by the user          -> Interrupted('cancelled')
* transient API error            -> Interrupted('queued', retry with backoff) while attempts remain
* other errors                   -> Interrupted('failed')
"""

from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import anyio
import psycopg
from psycopg.types.json import Jsonb

from intelligence.db import repo
from intelligence.runtime import JobOutcome, RateLimitMonitor, RuntimeEvent, RuntimeProfile, run_job
from intelligence.runtime.claude_runtime import Notes
from intelligence.runtime.live import LiveView

WORKSPACE_ROOT = Path(os.environ.get("INTELLIGENCE_WORKSPACES", "~/.intelligence/workspaces")).expanduser()
TRANSIENT_HTTP = {429, 500, 502, 503, 529}


class Interrupted(Exception):
    def __init__(self, status: str, reason: str, run_after: datetime | None = None) -> None:
        super().__init__(reason)
        self.status = status
        self.reason = reason
        self.run_after = run_after


@dataclass
class JobContext:
    conn: psycopg.Connection
    job: dict[str, Any]
    workspace: dict[str, Any]
    monitor: RateLimitMonitor
    cancel: anyio.Event = field(default_factory=anyio.Event)
    cost: float = 0.0
    sessions: int = 0
    usage_out: int = 0

    @property
    def id(self):
        return self.job["id"]

    @property
    def ws(self) -> str:
        return self.job["workspace_id"]

    async def session(self, prompt: str, profile: RuntimeProfile, *, notes: Notes | None = None) -> JobOutcome:
        if self.cancel.is_set():
            raise Interrupted("cancelled", "cancelled by user")
        base = self.conn.execute("SELECT coalesce(max(seq), 0) AS s FROM job_event WHERE job_id = %s",
                                 (self.id,)).fetchone()["s"]
        conn, job_id = self.conn, self.id

        def sink(ev: RuntimeEvent) -> None:
            ev = replace(ev, seq=base + ev.seq)
            if ev.type == "job.started":  # name the session, so a job's timeline shows its stages
                ev = replace(ev, data={**ev.data, "profile": profile.name})
            repo.insert_event(conn, job_id, ev)
            if ev.type == "job.started":
                repo.update_job(conn, job_id, session_id=ev.data.get("session_id"),
                                model=ev.data.get("model"), cli_version=ev.data.get("cli_version"))
            elif ev.type == "agent.spawned":
                repo.agent_spawned(conn, job_id, ev)
            elif ev.type == "task.started":
                repo.task_started(conn, job_id, ev)
            elif ev.type == "task.completed":
                repo.task_finished(conn, job_id, ev)

        def write_live(snap: dict[str, Any]) -> None:
            conn.execute("UPDATE research_job SET live = %s WHERE id = %s", (Jsonb(snap), job_id))
            conn.execute("SELECT pg_notify('job_live', %s)", (str(job_id),))

        view = LiveView(profile.name, write_live)
        self.monitor.store.job_id = job_id  # type: ignore[union-attr]
        try:
            outcome = await run_job(prompt, profile, workspace_root=WORKSPACE_ROOT, monitor=self.monitor,
                                    sink=sink, cancel_event=self.cancel,
                                    job_id=f"job-{str(job_id)[:8]}-{self.sessions + 1}", live=view.feed, notes=notes)
        finally:
            self.monitor.store.job_id = None  # type: ignore[union-attr]
            conn.execute("UPDATE research_job SET live = NULL WHERE id = %s", (job_id,))
            conn.execute("SELECT pg_notify('job_live', %s)", (str(job_id),))
        self.sessions += 1
        if outcome.result is not None:
            self.cost += float(outcome.result.total_cost_usd or 0)
            self.usage_out += int((outcome.result.usage or {}).get("output_tokens") or 0)
        repo.update_job(self.conn, job_id, notional_cost_usd=round(self.cost, 4),
                        usage={"sessions": self.sessions, "output_tokens": self.usage_out})
        return outcome

    def note(self, type_: str, **data: Any) -> None:
        """Add an event of our own to the job's timeline, between sessions."""
        seq = self.conn.execute("SELECT coalesce(max(seq), 0) + 1 AS s FROM job_event WHERE job_id = %s",
                                (self.id,)).fetchone()["s"]
        repo.insert_event(self.conn, self.id, RuntimeEvent(type=type_, seq=seq, ts=time.time(), job_id=str(self.id),
                                                           agent="main", data=data))

    def update(self, **fields: Any) -> None:
        repo.update_job(self.conn, self.id, **fields)

    def enqueue(self, kind: str, title: str, input: dict[str, Any], prompt: str | None = None) -> Any:
        """Follow-up job in the same workspace, linked to this one."""
        return repo.enqueue_job(self.conn, self.ws, prompt or title, kind=kind, title=title[:200],
                                parent_job_id=self.id, input=input, actor="system")

    def ensure(self, o: JobOutcome, *, allow_error: bool = False) -> bool:
        """Raise Interrupted for pause/cancel/retry/failure; return False for a tolerated error."""
        if o.refused or o.halted_reason:
            until = self.monitor.blocked_until()
            raise Interrupted("paused", o.refused or f"rate limit: {o.halted_reason}",
                              datetime.fromtimestamp(until, UTC) if until
                              else datetime.now(UTC) + timedelta(minutes=15))
        if o.cancelled and not o.timed_out:
            raise Interrupted("cancelled", "cancelled by user")
        r = o.result
        if r is not None and not r.is_error:
            return True
        if allow_error:
            return False
        if r is not None and r.api_error_status in TRANSIENT_HTTP and self.job["attempts"] < self.job["max_attempts"]:
            raise Interrupted("queued", f"retry after HTTP {r.api_error_status}",
                              datetime.now(UTC) + timedelta(minutes=2 * self.job["attempts"]))
        why = "timeout" if o.timed_out else (failure_reason(r.subtype, r.errors) if r else "no result from runtime")
        raise Interrupted("failed", why)


LIMITS = {"error_max_budget_usd": "a session reached its spending limit",
          "error_max_turns": "a session reached its turn limit"}


def failure_reason(subtype: str | None, errors: Any) -> str:
    """A runtime error in words: "a session reached its spending limit ($0.6)" rather than its code."""
    detail = "; ".join(str(e) for e in errors) if isinstance(errors, list) else str(errors or "")
    if subtype in LIMITS:
        amount = re.search(r"\$[\d.]+", detail)
        return LIMITS[subtype] + (f" ({amount.group(0)})" if amount else "")
    return f"{subtype}: {detail}" if detail else str(subtype)


def structured_profile(name: str, schema: dict[str, Any], *, tools: list[str] | None = None,
                       max_turns: int = 6, budget: float = 1.0, effort: str = "medium",
                       mcp_servers: dict | None = None, extra_allowed: list[str] | None = None) -> RuntimeProfile:
    """Single-agent session that must return JSON matching ``schema`` (structured output)."""
    from intelligence.runtime.claude_runtime import DEFAULT_MODEL

    tools = tools or []
    return RuntimeProfile(
        name=name, tools=tools, allowed_tools=[*tools, *(extra_allowed or [])], max_turns=max_turns,
        max_budget_usd=budget, effort=effort, model=DEFAULT_MODEL, mcp_servers=mcp_servers or {},
        output_format={"type": "json_schema", "schema": schema}, timeout_s=900,
    )


def text_profile(name: str, *, tools: list[str] | None = None, max_turns: int = 4, budget: float = 0.6,
                 effort: str = "medium", mcp_servers: dict | None = None,
                 extra_allowed: list[str] | None = None) -> RuntimeProfile:
    from intelligence.runtime.claude_runtime import DEFAULT_MODEL

    tools = tools or []
    return RuntimeProfile(name=name, tools=tools, allowed_tools=[*tools, *(extra_allowed or [])],
                          max_turns=max_turns, max_budget_usd=budget, effort=effort, model=DEFAULT_MODEL,
                          mcp_servers=mcp_servers or {}, timeout_s=900)


def obj(properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    """Compact JSON-schema object helper (closed, all listed properties required by default)."""
    return {"type": "object", "additionalProperties": False, "properties": properties,
            "required": required if required is not None else list(properties)}


S = {"type": "string"}
B = {"type": "boolean"}
SA = {"type": "array", "items": {"type": "string"}}


def enum(*values: str) -> dict[str, Any]:
    return {"type": "string", "enum": list(values)}
