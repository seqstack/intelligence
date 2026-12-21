"""Phase 0 runtime feasibility checks (design §11, Phase 0).

Usage (from the repo root, in the `intelligence` conda env):
    python phase0/run_phase0.py checks      # c1-c7 runtime checks (cheap)
    python phase0/run_phase0.py research    # r1 single-agent vs r2 multi-agent
    python phase0/run_phase0.py c3 c6       # any subset

Each run writes runs/phase0-<timestamp>/ with events.jsonl, results.json and
summary.md. Rate-limit state persists in runs/rate_limit_state.json so a
blocked or throttled subscription is respected across runs.
"""

from __future__ import annotations

import json
import sys
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import anyio
import jsonschema
from claude_agent_sdk.types import AgentDefinition

from intelligence.mcp_tools import FINDING_BUNDLE_SCHEMA, SERVER_NAME, StagingArea, make_server, tool_name
from intelligence.runtime import JobOutcome, RateLimitMonitor, RuntimeEvent, RuntimeProfile, run_job
from intelligence.runtime.events import MAIN

ROOT = Path(__file__).resolve().parents[1]
RUNS = ROOT / "runs"
EXPECTED_CLI = "2.1.339"

WEB_RESEARCHER = AgentDefinition(
    description="Researches one narrow factual question on the web and returns the answer with source URLs.",
    prompt=(
        "You are a focused web researcher. Answer only your assigned question using WebSearch and "
        "WebFetch. Prefer primary sources. Return: the answer, source URLs, the date checked and any "
        "uncertainty, in under 150 words."
    ),
    tools=["WebSearch", "WebFetch"],
    model="inherit",
    maxTurns=8,
)

SUBAGENT_LIMITS = {
    # Undocumented CLI env vars; Phase 0 records whether they take effect.
    "CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS": "3",
    "CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH": "1",
}


class Phase0:
    def __init__(self) -> None:
        self.run_dir = RUNS / time.strftime("phase0-%Y%m%d-%H%M%S")
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.workspaces = self.run_dir / "workspaces"
        self.monitor = RateLimitMonitor(RUNS / "rate_limit_state.json")
        self.events_file = (self.run_dir / "events.jsonl").open("a")
        self.results: list[dict[str, Any]] = []

    def sink(self, ev: RuntimeEvent) -> None:
        self.events_file.write(ev.to_json() + "\n")
        self.events_file.flush()
        if ev.type in {"job.started", "task.started", "agent.spawned", "finding.staged",
                       "rate_limit.changed", "rate_limit.decision", "job.completed", "job.failed",
                       "job.refused", "job.cancel_requested", "job.timeout"}:
            brief = {k: v for k, v in ev.data.items() if k in {
                "model", "cli_version", "description", "status", "utilization", "decision",
                "reason", "subtype", "terminal_reason", "notional_cost_usd", "findings", "task_id"}}
            print(f"    [{ev.job_id}] {ev.type} {ev.agent if ev.agent != MAIN else ''} {brief}")

    async def job(self, prompt: str, profile: RuntimeProfile, **kw: Any) -> JobOutcome:
        return await run_job(prompt, profile, workspace_root=self.workspaces, monitor=self.monitor,
                             sink=self.sink, **kw)

    def staging_with_events(self, job_hint: str) -> tuple[StagingArea, dict[str, Any]]:
        staging = StagingArea()

        def emit(type_: str, data: dict[str, Any]) -> None:
            self.sink(RuntimeEvent(type_, job_hint, 0, time.time(), "mcp", data))

        return staging, {SERVER_NAME: make_server(staging, emit)}

    def record(self, check_id: str, name: str, passed: bool | None, obs: dict[str, Any],
               jobs: list[JobOutcome]) -> None:
        res = {
            "id": check_id,
            "name": name,
            "passed": passed,
            "observations": obs,
            "jobs": [job_summary(j) for j in jobs],
        }
        self.results.append(res)
        mark = {True: "PASS", False: "FAIL", None: "INFO"}[passed]
        print(f"  => {check_id} {mark}: {json.dumps(obs, default=str)[:400]}\n")

    def write(self) -> None:
        self.events_file.close()
        payload = {"results": self.results, "rate_limit": self.monitor.summary()}
        (self.run_dir / "results.json").write_text(json.dumps(payload, indent=2, default=str))
        (self.run_dir / "summary.md").write_text(render_summary(self.results, self.monitor))
        print(f"\nWrote {self.run_dir}")


def job_summary(j: JobOutcome) -> dict[str, Any]:
    r = j.result
    return {
        "job_id": j.job_id,
        "profile": j.profile,
        "session_id": j.session_id,
        "refused": j.refused,
        "halted_reason": j.halted_reason,
        "cancelled": j.cancelled,
        "cancel_latency_s": round(j.cancel_latency_s, 2) if j.cancel_latency_s else None,
        "timed_out": j.timed_out,
        "wall_s": round(j.wall_s, 1),
        "process_left": j.process_left,
        "job_pids": j.job_pids,
        "result": None if r is None else {
            "subtype": r.subtype,
            "is_error": r.is_error,
            "terminal_reason": r.terminal_reason,
            "num_turns": r.num_turns,
            "duration_ms": r.duration_ms,
            "notional_cost_usd": r.total_cost_usd,
            "usage": r.usage,
            "permission_denials": r.permission_denials,
            "errors": r.errors,
        },
        "event_counts": count_types(j.events),
        "stderr_tail": j.stderr_tail[-5:],
    }


def count_types(events: list[RuntimeEvent]) -> dict[str, int]:
    out: dict[str, int] = {}
    for e in events:
        out[e.type] = out.get(e.type, 0) + 1
    return out


def final_text(j: JobOutcome) -> str:
    texts = [e.data["text"] for e in j.events if e.type == "agent.text" and e.agent == MAIN]
    return texts[-1] if texts else ""


def denied_tools(j: JobOutcome) -> list[str]:
    denials = (j.result.permission_denials if j.result else None) or []
    return [d.get("tool_name", str(d)) if isinstance(d, dict) else str(d) for d in denials]


# --------------------------------------------------------------------------- checks

async def c1_stream_init(p: Phase0) -> None:
    j = await p.job("Reply with exactly: OK", RuntimeProfile("c1", max_turns=1, max_budget_usd=0.2))
    init = (j.events_of("job.started") or [None])[0]
    d = init.data if init else {}
    obs = {
        "model": d.get("model"),
        "cli_version": d.get("cli_version"),
        "api_key_source": d.get("api_key_source"),
        "tools": d.get("tools"),
        "mcp_servers": d.get("mcp_servers"),
        "skills": d.get("skills"),
        "plugins": d.get("plugins"),
        "reply": final_text(j),
        "rate_limit_events": len(j.events_of("rate_limit.changed")),
    }
    # Builtin plugins ship inside the CLI binary and cannot be unloaded; anything
    # from the user's own plugin directories would be a leak.
    non_builtin = [pl for pl in d.get("plugins") or [] if pl.get("path") != "builtin"]
    # The init frame lists the CLI's bundled skills even with skills=[]; what
    # matters is that the user's own skills don't load and no Skill tool exists.
    user_skills_dir = Path.home() / ".claude" / "skills"
    user_skills = {s.name for s in user_skills_dir.iterdir()} if user_skills_dir.exists() else set()
    leaked = sorted(user_skills & set(d.get("skills") or []))
    obs.update(non_builtin_plugins=non_builtin, user_skills_leaked=leaked,
               skill_tool_available="Skill" in (d.get("tools") or []))
    passed = bool(
        init and j.result and not j.result.is_error
        and d.get("cli_version") == EXPECTED_CLI
        and d.get("api_key_source") == "none"
        and not d.get("mcp_servers") and not non_builtin and not leaked
        and not obs["skill_tool_available"]
    )
    p.record("c1", "Stream parsing, init metadata, subscription auth, settings isolation", passed, obs, [j])


async def c2_permission_fail_closed(p: Phase0) -> None:
    prof = RuntimeProfile("c2", tools=["Bash", "WebFetch"], allowed_tools=[], max_turns=4, max_budget_usd=0.3)
    j = await p.job(
        "Run the shell command `echo phase0-bash-ran` with Bash, then fetch https://example.com with "
        "WebFetch. Report exactly what happened for each tool, including any errors.",
        prof,
    )
    completed = j.events_of("tool.completed")
    succeeded = [e for e in completed if not e.data.get("is_error")]
    obs = {"denied": denied_tools(j), "hook_denials": j.hook_denials, "tool_results": len(completed),
           "successful_tool_results": len(succeeded), "reply": final_text(j)[:300]}
    passed = not succeeded and "phase0-bash-ran" not in json.dumps([e.data for e in completed])
    p.record("c2", "Fail-closed permissions (dontAsk, nothing allowlisted)", passed, obs, [j])


async def c3_mcp_boundary(p: Phase0) -> None:
    staging, servers = p.staging_with_events("c3")
    prof = RuntimeProfile(
        "c3", tools=[], mcp_servers=servers,
        allowed_tools=[tool_name("search_knowledge"), tool_name("submit_findings")],
        max_turns=8, max_budget_usd=0.5,
    )
    bundle = {
        "task_id": "phase0-c3", "status": "completed",
        "findings": [{
            "statement": "example.com is reserved for use in documentation examples.",
            "evidence": [{"url": "https://www.iana.org/help/example-domains", "locator": "page body",
                          "relation": "supports"}],
            "verification_status": "pending",
        }],
    }
    j = await p.job(
        "Do these steps in order, one tool call at a time, and report each tool's result:\n"
        "1. Call search_knowledge with query 'phase0 test'.\n"
        f"2. Call submit_findings with exactly these arguments: {json.dumps(bundle)}\n"
        "3. Call submit_findings again with the identical arguments.\n"
        "4. Call publish_knowledge with statement 'example.com is reserved for documentation.'",
        prof,
    )
    obs = {
        "knowledge_queries": staging.knowledge_queries,
        "bundles_staged": len(staging.bundles),
        "duplicates_detected": staging.duplicates,
        "publish_reached_handler": len(staging.publish_attempts),
        "denied": denied_tools(j),
    }
    passed = (
        len(staging.knowledge_queries) == 1 and len(staging.bundles) == 1 and staging.duplicates == 1
        and not staging.publish_attempts
        and any("publish_knowledge" in t for t in obs["denied"])
    )
    p.record("c3", "In-process MCP tools, idempotent staging, publish denied", passed, obs, [j])


async def c4_structured_output(p: Phase0) -> None:
    prof = RuntimeProfile(
        "c4", max_turns=3, max_budget_usd=0.3,
        output_format={"type": "json_schema", "schema": FINDING_BUNDLE_SCHEMA},
    )
    j = await p.job(
        "Without using tools, produce a finding bundle with task_id 'phase0-c4' and status 'partial' "
        "containing one finding: PostgreSQL provides a jsonb data type. Evidence: url "
        "https://www.postgresql.org/docs/current/datatype-json.html, locator 'Section 8.14', relation "
        "'supports'. verification_status 'pending', confidence 'high'.",
        prof,
    )
    so = j.result.structured_output if j.result else None
    try:
        jsonschema.validate(so, FINDING_BUNDLE_SCHEMA)
        valid, err = True, None
    except jsonschema.ValidationError as e:
        valid, err = False, e.message
    obs = {"structured_output": so, "schema_valid": valid, "error": err}
    p.record("c4", "Structured output against the worker output contract", valid, obs, [j])


async def c5_resume(p: Phase0) -> None:
    a = await p.job("Remember this code word: heliotrope-42. Reply only with: noted",
                    RuntimeProfile("c5a", max_turns=1, max_budget_usd=0.2))
    b = await p.job("What was the code word I gave you? Reply with the word only.",
                    RuntimeProfile("c5b", max_turns=1, max_budget_usd=0.2, resume=a.session_id))
    reply = final_text(b)
    obs = {"session_a": a.session_id, "session_b": b.session_id, "reply": reply,
           "same_session_id": a.session_id == b.session_id}
    passed = "heliotrope-42" in reply
    p.record("c5", "Resume by exact session id", passed, obs, [a, b])


def subagent_profile(name: str, budget: float, turns: int = 14) -> RuntimeProfile:
    return RuntimeProfile(
        name, tools=["Agent", "WebSearch", "WebFetch"], allowed_tools=["Agent", "WebSearch", "WebFetch"],
        agents={"web_researcher": WEB_RESEARCHER}, max_turns=turns, max_budget_usd=budget,
        env=SUBAGENT_LIMITS, multi_agent=True,
    )


async def c6_subagents(p: Phase0) -> None:
    j = await p.job(
        "Delegate these two independent questions to two web_researcher subagents running in parallel "
        "(one question each). Do not research yourself. Then consolidate a short answer with sources.\n"
        "(a) What is the latest released version of pgvector, and which PostgreSQL major versions does it "
        "support? Use its GitHub repository.\n"
        "(b) What is the latest PostgreSQL 15 minor release and the end-of-life date for PostgreSQL 15? "
        "Use postgresql.org.",
        subagent_profile("c6", budget=2.0),
    )
    worker_tools = [e for e in j.events_of("tool.started") if e.agent != MAIN]
    web_ok = [e for e in j.events_of("tool.completed") if e.agent != MAIN and not e.data.get("is_error")]
    hooked = {k: v for k, v in j.hook_attribution.items() if v.get("agent_id")}
    obs = {
        "agents_spawned": len(j.events_of("agent.spawned")),
        "tasks_started": len(j.events_of("task.started")),
        "tasks_completed": [e.data.get("status") for e in j.events_of("task.completed")],
        "task_usage": [e.data.get("usage") for e in j.events_of("task.completed")],
        "worker_tool_calls": len(worker_tools),
        "worker_tools_used": sorted({e.data["tool"] for e in worker_tools}),
        "worker_successful_results": len(web_ok),
        "hook_attributed_tool_calls": len(hooked),
        "distinct_hook_agent_ids": len({v["agent_id"] for v in hooked.values()}),
        "turns_seen": len(j.results),
        "waited_for_workers": len(j.events_of("job.waiting_for_workers")),
        "answer": final_text(j)[:1200],
    }
    passed = bool(
        j.result and not j.result.is_error and obs["agents_spawned"] >= 2 and obs["worker_tool_calls"] > 0
        and obs["worker_successful_results"] > 0 and obs["distinct_hook_agent_ids"] >= 2
        and len(obs["tasks_completed"]) >= 2 and all(s == "completed" for s in obs["tasks_completed"])
    )
    p.record("c6", "Native subagents, parallel delegation, web tools, worker attribution", passed, obs, [j])


async def c7_cancel(p: Phase0) -> None:
    j = await p.job(
        "Delegate three web_researcher subagents in parallel: (a) list every pgvector release with dates; "
        "(b) summarize every PostgreSQL 15 minor release; (c) the history of the Homebrew postgresql@15 "
        "formula. Then consolidate a detailed report.",
        subagent_profile("c7", budget=2.0),
        cancel_after_first_task_s=8,
    )
    r = j.result
    obs = {
        "cancelled": j.cancelled,
        "cancel_latency_s": j.cancel_latency_s,
        "terminal_reason": r.terminal_reason if r else None,
        "result_subtype": r.subtype if r else None,
        "events_persisted_before_end": len(j.events),
        "tasks_started": len(j.events_of("task.started")),
        "task_end_states": [e.data.get("status") for e in j.events_of("task.completed")]
        + [e.data.get("status") for e in j.events_of("task.updated")],
        "stop_failures": [e.data for e in j.events_of("task.stop_failed")],
        "process_left": j.process_left,
    }
    passed = bool(j.cancelled and j.process_left is False and (j.cancel_latency_s or 99) < 20)
    p.record("c7", "Cancellation mid-delegation, latency, process cleanup", passed, obs, [j])


async def c8_rate_limits(p: Phase0) -> None:
    s = p.monitor.summary()
    obs = {
        "events_observed_this_run": s["events_observed"],
        "snapshots": s["snapshots"],
        "decisions": sorted({h["decision"] for h in s["history"]}),
    }
    passed = s["events_observed"] > 0 and "halt" not in obs["decisions"]
    p.record("c8", "RateLimitEvent observed and fed to the monitor", passed, obs, [])


# --------------------------------------------------------------------------- research

RESEARCH_QUESTION = (
    "According to Google Search Central's official documentation, what are the required and recommended "
    "properties for Product structured data, and how do the requirements differ between product snippets "
    "and merchant listings? Separately: what does Google's own documentation say about whether "
    "structured data affects ranking, and is there credible independent evidence that agrees or disagrees?"
)

RESEARCH_RULES = (
    "Rules: call search_knowledge first. Prefer primary sources (developers.google.com). For every claim "
    "record the exact URL and a locator (section heading). Keep Google documentation, independent "
    "evidence and industry opinion distinct. Mark anything you could not verify. "
    "Submit claims with submit_findings (each claim needs evidence or verification_status='unsupported'). "
    "Finish with a concise report of at most 300 words."
)


async def r1_single(p: Phase0) -> None:
    staging, servers = p.staging_with_events("r1")
    prof = RuntimeProfile(
        "r1-single", tools=["WebSearch", "WebFetch"], mcp_servers=servers,
        allowed_tools=["WebSearch", "WebFetch", tool_name("search_knowledge"), tool_name("submit_findings")],
        max_turns=40, max_budget_usd=3.0, effort="medium", timeout_s=1200,
    )
    j = await p.job(f"{RESEARCH_QUESTION}\n\n{RESEARCH_RULES} Use task_id 'r1'.", prof)
    p.record("r1", "Research task: single agent", None, research_metrics(j, staging), [j])


RESEARCH_WORKERS = {
    "docs_researcher": AgentDefinition(
        description="Extracts exact requirements from Google Search Central primary documentation.",
        prompt=(
            "You research Google's primary documentation (developers.google.com/search). Extract exact "
            "required/recommended properties and stated policies with URLs and section headings. Submit "
            "your claims with submit_findings using your assigned task_id, then reply with a short summary."
        ),
        tools=["WebSearch", "WebFetch", tool_name("submit_findings")],
        model="inherit", maxTurns=20,
    ),
    "challenger": AgentDefinition(
        description="Looks for independent evidence and counterevidence about structured data and ranking.",
        prompt=(
            "You look for credible independent evidence (studies, Google statements in other venues) that "
            "supports or challenges claims about structured data and rankings. Distinguish evidence from "
            "opinion. Submit claims with submit_findings using your assigned task_id, then reply briefly."
        ),
        tools=["WebSearch", "WebFetch", tool_name("submit_findings")],
        model="inherit", maxTurns=20,
    ),
}


async def r2_multi(p: Phase0) -> None:
    staging, servers = p.staging_with_events("r2")
    prof = RuntimeProfile(
        "r2-multi", tools=["Agent", "WebSearch", "WebFetch"], mcp_servers=servers,
        allowed_tools=["Agent", "WebSearch", "WebFetch", tool_name("search_knowledge"),
                       tool_name("submit_findings")],
        agents=RESEARCH_WORKERS, max_turns=40, max_budget_usd=3.0, effort="medium",
        env=SUBAGENT_LIMITS, multi_agent=True, timeout_s=1200,
    )
    j = await p.job(
        f"{RESEARCH_QUESTION}\n\nYou are the research lead. Delegate in parallel: docs_researcher "
        "(task_id 'r2-docs') for the documentation questions and challenger (task_id 'r2-challenge') for "
        "the ranking-evidence question. Then deduplicate, keep conflicting findings distinct, and submit "
        "a consolidated bundle with task_id 'r2-consolidated'.\n\n" + RESEARCH_RULES,
        prof,
    )
    p.record("r2", "Research task: native multi-agent", None, research_metrics(j, staging), [j])


def research_metrics(j: JobOutcome, staging: StagingArea) -> dict[str, Any]:
    urls = [e["url"] for f in staging.findings for e in f.get("evidence", [])]
    domains = sorted({urlparse(u).netloc for u in urls})
    r = j.result
    usage = (r.usage or {}) if r else {}
    return {
        "terminal": None if r is None else f"{r.subtype}/{r.terminal_reason}",
        "wall_s": round(j.wall_s, 1),
        "notional_cost_usd": r.total_cost_usd if r else None,
        "output_tokens": usage.get("output_tokens"),
        "input_tokens_incl_cache": sum(usage.get(k, 0) or 0 for k in (
            "input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")),
        "web_searches": (usage.get("server_tool_use") or {}).get("web_search_requests"),
        "tool_calls": len(j.events_of("tool.started")),
        "workers": len(j.events_of("agent.spawned")),
        "bundles_staged": len(staging.bundles),
        "bundles_rejected": len(staging.rejected),
        "duplicate_submissions": staging.duplicates,
        "claims": len(staging.findings),
        "claims_unsupported": sum(1 for f in staging.findings if f["verification_status"] == "unsupported"),
        "evidence_links": len(urls),
        "unique_urls": len(set(urls)),
        "domains": domains,
        "primary_source_share": round(sum("developers.google.com" in u for u in urls) / len(urls), 2)
        if urls else None,
        "report": final_text(j)[:2500],
        "bundles": list(staging.bundles.values()),
    }


# --------------------------------------------------------------------------- summary

def render_summary(results: list[dict[str, Any]], monitor: RateLimitMonitor) -> str:
    lines = ["# Phase 0 results", "", "| Check | Result | Key observations |", "|---|---|---|"]
    for r in results:
        mark = {True: "PASS", False: "FAIL", None: "info"}[r["passed"]]
        obs = {k: v for k, v in r["observations"].items() if k not in {"report", "bundles", "answer",
                                                                       "structured_output"}}
        lines.append(f"| {r['id']} {r['name']} | {mark} | `{json.dumps(obs, default=str)[:300]}` |")
    lines += ["", "## Rate limits", "", "```json", json.dumps(monitor.summary()["snapshots"], indent=2),
              "```"]
    for r in results:
        if r["id"].startswith("r"):
            lines += ["", f"## {r['id']} report", "", r["observations"].get("report", "")]
    return "\n".join(lines) + "\n"


CHECKS: dict[str, Callable[[Phase0], Awaitable[None]]] = {
    "c1": c1_stream_init, "c2": c2_permission_fail_closed, "c3": c3_mcp_boundary,
    "c4": c4_structured_output, "c5": c5_resume, "c6": c6_subagents, "c7": c7_cancel,
    "r1": r1_single, "r2": r2_multi,
}
GROUPS = {"checks": ["c1", "c2", "c3", "c4", "c5", "c6", "c7"], "research": ["r1", "r2"]}


async def main(argv: list[str]) -> None:
    selected: list[str] = []
    for a in argv or ["checks"]:
        selected += GROUPS.get(a, [a])
    p = Phase0()
    try:
        for cid in selected:
            print(f"-- {cid}: {CHECKS[cid].__name__}")
            try:
                await CHECKS[cid](p)
            except Exception as e:  # a failed check must not lose the others
                p.record(cid, CHECKS[cid].__name__, False, {"exception": repr(e)}, [])
        await c8_rate_limits(p)
    finally:
        p.write()


if __name__ == "__main__":
    anyio.run(main, sys.argv[1:])
