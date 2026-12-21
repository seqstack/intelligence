"""Job profiles: which tools, workers and limits a research mode may use.

Workers are domain-neutral task templates (design §3.2, §8). The workspace
supplies domain context; the lead decides which workers to use, if any.
Phase 0 showed multi-agent research costs ~3x a single agent, so 'quick' is
single-agent and 'research' makes delegation available rather than mandatory.

'auto' is the default: the lead decides whether to split the question and into how many
helpers, with no limit on agents, turns or spend (owner's decision, 2026-12-09, to learn what
works best). What still stops an auto run: the subscription rate limit, the owner, and a
wall-clock guard against a stuck session.
"""

from __future__ import annotations

import re
from typing import Any

from claude_agent_sdk.types import AgentDefinition

from intelligence.mcp_tools import tool_name
from intelligence.runtime import RuntimeProfile
from intelligence.runtime.claude_runtime import DEFAULT_MODEL
from intelligence.services.claim_text import WRITING_RULES

WEB = ["WebSearch", "WebFetch"]
SEARCH_KNOWLEDGE = tool_name("search_knowledge")
SUBMIT = tool_name("submit_findings")
RECALL = tool_name("recall_memories")
PRINCIPLES = tool_name("get_principles")

WORKERS: dict[str, AgentDefinition] = {
    "researcher": AgentDefinition(
        description="Investigates one focused sub-question from primary sources and stages its findings.",
        prompt=(
            "You investigate one focused sub-question. Search iteratively and fetch primary sources. "
            "For every claim record the exact URL and a locator (section heading, table or page). "
            "Distinguish primary documentation, peer-reviewed or independent evidence, and opinion. "
            "Mark anything you could not verify. State each claim as a fact about its subject; the source "
            "goes in the evidence, not the sentence. Notes about the research (could not access, no results) "
            "are coverage gaps, not claims. Submit your claims with submit_findings using the "
            "task_id the lead gave you, then reply with a short summary and any coverage gaps."
        ),
        tools=[*WEB, SUBMIT],
        model="inherit",
        maxTurns=20,
    ),
    "challenger": AgentDefinition(
        description="Searches for counterevidence, limitations and cases where a conclusion does not hold.",
        prompt=(
            "You look for credible evidence that challenges or limits the working conclusions you are "
            "given: contradicting studies, documented exceptions, retractions, scope limits. Distinguish "
            "evidence from opinion. Each finding you submit states what the evidence shows, and its relation "
            "describes that finding's own statement: a source that backs your statement is 'supports', even "
            "when the statement overturns a working conclusion. Use 'challenges' only for a source that "
            "contradicts the statement it is attached to. Submit with submit_findings using the task_id the "
            "lead gave you, then reply briefly."
        ),
        tools=[*WEB, SUBMIT],
        model="inherit",
        maxTurns=20,
    ),
    "verifier": AgentDefinition(
        description="Checks that cited sources actually support the staged claims.",
        prompt=(
            "You verify claims against their cited sources. Fetch each source, check that the locator "
            "exists and that the source supports the statement as written, and flag unsupported "
            "conclusions or scope overreach. Submit corrected or flagged claims with submit_findings "
            "(verification_status 'verified' or 'unsupported') using the task_id the lead gave you."
        ),
        tools=[*WEB, SUBMIT],
        model="inherit",
        maxTurns=20,
    ),
}

# Claude Code's own limits (20+ helpers at once, 200 searches a session) can be raised, not removed.
UNCAPPED = "10000"

MODES: dict[str, dict[str, Any]] = {
    "auto": {"max_turns": None, "max_budget_usd": None, "effort": "medium", "workers": True,
             "concurrent": UNCAPPED, "searches": UNCAPPED, "timeout_s": 4 * 3600},
    "quick": {"max_turns": 30, "max_budget_usd": 2.0, "effort": "medium", "workers": False},
    "research": {"max_turns": 60, "max_budget_usd": 5.0, "effort": "medium", "workers": True},
    "evidence_review": {"max_turns": 80, "max_budget_usd": 8.0, "effort": "high", "workers": True},
}

RULES = """Rules:
- Call search_knowledge first and build on approved claims instead of re-researching them. You may also
  call recall_memories (past experiences in this workspace) and get_principles (approved judgment rules).
- Prefer primary sources. For every claim record the exact URL and a locator (section heading, table or page),
  and the source's title if you saw it.
- Keep primary documentation, independent evidence, expert opinion and commercial claims distinct.
- Agreement between agents is not independent evidence; papers reusing one dataset are one source of evidence.
- Keep conflicting findings as separate claims; never silently merge them.
{writing}
- Mark anything you could not verify (verification_status 'unsupported'); never invent sources.
- Do not put confidential project details into web searches.
- Stage claims with submit_findings. You cannot publish knowledge; a human reviews everything.
- Finish with a concise report (at most 400 words): answer, key evidence, disagreements, gaps."""

LEAD_DELEGATION = """You are the research lead. You may delegate focused sub-questions to the researcher,
challenger and verifier subagents when breadth or independent checking justifies the extra cost; answer
simple questions yourself. Give each worker its own task_id ('{prefix}-<role>-<n>'), a focused objective
and completion criteria. After workers finish, consolidate: deduplicate equivalent claims, keep conflicts
distinct, and submit a consolidated bundle with task_id '{prefix}-consolidated'."""

AUTO_DELEGATION = """You are the research lead, and you decide how many agents this question needs.
First check what is already known, then write one short line that starts with "Plan:" and says whether you
work alone or which sub-questions you split it into, and why. The owner reads it to see how you decided.
- Narrow question, or one a few sources can settle: work alone.
- Broad question, several separable parts, or a request for a deep dive: start one researcher for each part
  that can be investigated independently. There is no limit on how many. Start them in parallel.
- Add a challenger where conclusions are contested or matter, and a verifier where sources look weak.
- Give no two helpers the same ground: overlap adds cost, not evidence.
- When helpers report back, start more if an important part is still uncovered.
Give each helper a short, distinct description that names its part (two to five words), its own task_id
('{prefix}-<role>-<n>'), a focused objective and completion criteria. After helpers finish, consolidate:
deduplicate equivalent claims, keep conflicts distinct, and submit a consolidated bundle with task_id
'{prefix}-consolidated'. If you work alone, submit with task_id '{prefix}-lead'."""


NOTE = """A note from the owner, added while you work:

{text}

Where it differs from the request, the note wins. Stay within what it asks; it is not a reason to widen the rest.
- Start your next message with one line, "Note: " and then what you will do about it. The owner reads that line.
- {how}
- If you had already finished the report, do what the note asks and then write the complete report again: your
  last message is the one that is kept."""


def note_message(text: str, *, alone: bool) -> str:
    """A note as the running agent gets it."""
    return NOTE.format(text=text.strip(), how=(
        "If it opens new ground, look into it yourself." if alone else
        "Leave helpers that are working alone. If the note opens new ground, start a helper for it; if it is small, "
        "do it yourself. If it makes a helper's part pointless, ignore that part when you consolidate."))


NOTE_LINE = re.compile(r"\A[\s*_#>-]*note\s*:[\s*_]*([^\n]+)\n*", re.IGNORECASE)


def report_after_notes(texts: list[str]) -> str:
    """The report to keep, from what the agent ended with each time. A note read after the report was written can
    end in a short reply instead of a new report; then the earlier one stands."""
    report = ""
    for text in texts:
        body = NOTE_LINE.sub("", text).strip()
        if body and len(body) >= len(report) * 0.4:
            report = body
    return report


def build_prompt(job: dict[str, Any], workspace: dict[str, Any], *, alone: bool = False,
                 notes: list[str] | None = None) -> str:
    cfg = workspace.get("config") or {}
    prefix = f"job-{str(job['id'])[:8]}"
    parts = [
        f"Workspace: {workspace['name']} — {workspace['description']}",
        f"Source policy: {cfg.get('source_policy', 'Prefer primary and peer-reviewed sources.')}",
        "",
        "Research request:",
        job["prompt"].strip(),
        "",
    ]
    if notes:
        parts += ["Notes the owner added to the request (where they differ from it, the notes win):",
                  *(f"- {n.strip()}" for n in notes), ""]
    brief = ((job.get("input") or {}).get("brief") or "").strip()
    if brief:
        parts += ["Background: the conversation this request came from, in brief. It gives the owner's goal, "
                  "constraints and preferences; research the request above with them in mind. Anything it says about "
                  "the world is unverified: check it like any other claim, don't build on it.",
                  brief, ""]
    parts.append(RULES.format(writing=WRITING_RULES))
    if job["mode"] == "auto" and not alone:
        parts += ["", AUTO_DELEGATION.format(prefix=prefix)]
    elif MODES[job["mode"]]["workers"] and not alone:
        parts += ["", LEAD_DELEGATION.format(prefix=prefix)]
    else:
        parts += ["", f"Work alone. Use task_id '{prefix}-lead' when submitting findings."]
    return "\n".join(parts)


def build_profile(job: dict[str, Any], mcp_servers: dict[str, Any], *, alone: bool = False) -> RuntimeProfile:
    """``alone`` withholds helpers from a mode that would allow them."""
    mode = MODES[job["mode"]]
    workers = mode["workers"] and not alone
    allowed = [*WEB, SEARCH_KNOWLEDGE, SUBMIT, RECALL, PRINCIPLES]
    tools = list(WEB)
    agents = None
    env: dict[str, str] = {}
    if workers:
        tools.append("Agent")
        allowed.append("Agent")
        agents = WORKERS
        env = {"CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS": mode.get("concurrent", "3"),
               "CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH": "1"}
    if mode.get("searches"):
        env["CLAUDE_CODE_MAX_WEB_SEARCHES_PER_SESSION"] = mode["searches"]
    return RuntimeProfile(
        name=f"research:{job['mode']}",
        tools=tools,
        allowed_tools=allowed,
        mcp_servers=mcp_servers,
        agents=agents,
        max_turns=mode["max_turns"],
        max_budget_usd=mode["max_budget_usd"],
        effort=mode["effort"],
        model=DEFAULT_MODEL,
        multi_agent=workers,
        env=env,
        timeout_s=mode.get("timeout_s", 1800),
    )


def profile_snapshot(p: RuntimeProfile) -> dict[str, Any]:
    """JSON-safe record of what a job was allowed to do."""
    return {
        "name": p.name, "tools": p.tools, "allowed_tools": p.allowed_tools, "max_turns": p.max_turns,
        "max_budget_usd": p.max_budget_usd, "effort": p.effort, "model": p.model,
        "workers": sorted(p.agents) if p.agents else [], "env": p.env, "timeout_s": p.timeout_s,
    }
