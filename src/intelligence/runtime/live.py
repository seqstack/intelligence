"""Live view of a running session: what the agent is writing right now, readable and throttled.

The SDK streams raw deltas (text, tool input JSON, thinking). ``LiveView`` folds them into a small
snapshot: per agent, what it is doing and the tail of its output. Structured output arrives as
partial JSON; ``readable_json`` turns it into the prose inside it, so a lesson being written reads as a
lesson, not as escaped JSON. Snapshots are not durable events; the caller writes them at most every
``every_s`` seconds and clears them when the session ends.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from typing import Any

TAIL = 1600

DOING = {
    "WebSearch": "searching the web", "WebFetch": "reading a page", "Agent": "starting a helper",
    "StructuredOutput": "writing", "mcp__intelligence__search_knowledge": "checking your knowledge",
    "mcp__intelligence__recall_memories": "recalling memories", "mcp__intelligence__get_principles": "reading principles",
    "mcp__intelligence__submit_findings": "submitting findings", "mcp__intelligence__publish_knowledge": "publishing",
    "mcp__intelligence__record_verdict": "giving a verdict",
}

_PAIR = re.compile(r'"([A-Za-z_][A-Za-z0-9_]*)"\s*:\s*"((?:[^"\\]|\\.)*)("?)')
_ESC = re.compile(r'\\(u[0-9a-fA-F]{4}|.)')


def _unescape(s: str) -> str:
    def one(m: re.Match) -> str:
        c = m.group(1)
        if c.startswith("u") and len(c) == 5:
            return chr(int(c[1:], 16))
        return {"n": "\n", "t": "\t", "r": "", '"': '"', "\\": "\\", "/": "/"}.get(c, c)
    return _ESC.sub(one, s.rstrip("\\"))


def readable_json(partial: str) -> str:
    """The string values inside a (possibly unfinished) JSON object, as text. Short labels are skipped."""
    parts = []
    for key, val, _closed in _PAIR.findall(partial):
        text = _unescape(val).strip()
        if len(text) < 3 or key in ("id", "url", "finding_id", "claim_id", "style_key", "level", "format"):
            continue
        parts.append(text)
    return "\n\n".join(parts)


class LiveView:
    """Folds one session's stream into a snapshot. Every agent in the session (the lead, and each helper it started)
    keeps its own state, so helpers that work at the same time never write into each other's text.

    The snapshot's top-level ``agent``, ``doing`` and ``text`` describe the agent that was active last (what the
    session's live view always showed); ``agents`` lists every agent, most recently active first."""

    MAX_AGENTS = 8

    def __init__(self, stage: str, write: Callable[[dict[str, Any]], None], every_s: float = 0.7,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.stage, self.write, self.every_s, self.clock = stage, write, every_s, clock
        self.agent = "main"   # the agent that was active last
        self.agents: dict[str, dict[str, Any]] = {}
        self.words = 0        # across the whole session
        self.last = 0.0
        self.started = clock()
        self.dirty = False

    def _state(self, agent: str) -> dict[str, Any]:
        if agent not in self.agents:
            now = self.clock()
            self.agents[agent] = {"doing": "thinking", "text": "", "json": "", "tool": None, "words": 0,
                                  "since": now, "seen": now}
        return self.agents[agent]

    @staticmethod
    def _set(a: dict[str, Any], doing: str, now: float) -> None:
        if a["doing"] != doing:
            a["doing"], a["since"] = doing, now

    def feed(self, agent: str, ev: dict[str, Any]) -> None:
        t = ev.get("type")
        now = self.clock()
        if t == "content_block_start":
            a = self._state(agent)
            block = ev.get("content_block") or {}
            self.agent, a["seen"] = agent, now
            if block.get("type") == "tool_use":
                a["tool"], a["json"] = block.get("name"), ""
                a["doing"], a["since"] = DOING.get(a["tool"] or "", f"using {a['tool']}"), now
            elif block.get("type") == "thinking":
                self._set(a, "thinking", now)
            elif block.get("type") == "text":
                a["tool"] = None
                self._set(a, "writing", now)
            self.dirty = True
        elif t == "content_block_delta":
            a = self._state(agent)
            self.agent, a["seen"] = agent, now
            d = ev.get("delta") or {}
            if d.get("type") == "text_delta":
                chunk = d.get("text") or ""
                a["text"] = (a["text"] + chunk)[-TAIL * 2:]
                n = len(chunk.split())
                a["words"] += n
                self.words += n
                self._set(a, "writing", now)
                self.dirty = True
            elif d.get("type") == "input_json_delta":
                chunk = d.get("partial_json") or ""
                a["json"] += chunk
                if a["tool"] == "StructuredOutput":
                    n = len(re.findall(r"[A-Za-z]{2,}", chunk))
                    a["words"] += n
                    self.words += n
                self.dirty = True
        self.flush()

    @staticmethod
    def _view(a: dict[str, Any]) -> tuple[str, str]:
        """What the agent is doing, with its target, and the text to show for it."""
        tool = a["tool"]
        if tool == "StructuredOutput":
            return a["doing"], readable_json(a["json"])
        if tool:
            target = readable_json(a["json"])
            return DOING.get(tool, f"using {tool}") + (f": {target[:160]}" if target else ""), a["text"]
        return a["doing"], a["text"]

    def snapshot(self) -> dict[str, Any]:
        now = self.clock()
        current = self.agents.get(self.agent) or {"doing": "thinking", "text": "", "json": "", "tool": None,
                                                  "words": 0, "since": now, "seen": now}
        doing, out = self._view(current)
        agents = []
        for key, a in sorted(self.agents.items(), key=lambda kv: -kv[1]["seen"])[:self.MAX_AGENTS]:
            a_doing, a_out = self._view(a)
            agents.append({"id": key, "doing": a_doing, "text": a_out[-TAIL:], "words": a["words"],
                           "tool": a["tool"], "for_s": round(now - a["since"], 1), "seen_s": round(now - a["seen"], 1)})
        return {"stage": self.stage, "agent": self.agent, "doing": doing, "text": out[-TAIL:],
                "words": self.words, "seconds": round(now - self.started, 1), "agents": agents}

    def flush(self, force: bool = False) -> None:
        now = self.clock()
        if not self.dirty or (not force and now - self.last < self.every_s):
            return
        self.last, self.dirty = now, False
        self.write(self.snapshot())


def as_json(v: dict[str, Any]) -> str:
    return json.dumps(v, ensure_ascii=False)
