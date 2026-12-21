"""Make the agents' work inspectable.

* ``ROLES``: every job kind (and named session) as an agent role in plain words.
* ``job_story``: a run's recorded events as readable steps ("Searched ...", "Read ...") with who did them.
* ``claim_trail``: how we know a claim, from the research run through the source passage, the independent
  verdict and the decision, to where it is used and how it was challenged.
* ``runs`` / ``running``: the Engine room's feed of runs by role, and what is running now with its live output.
"""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import urlparse
from uuid import UUID

import psycopg

from intelligence.db import repo
from intelligence.profiles import NOTE_LINE
from intelligence.services import notes, sources

# kind -> (role key, agent name, what it does)
ROLES: dict[str, tuple[str, str, str]] = {
    "research": ("research", "Researcher", "Searches the web and your knowledge, stages findings with quotes"),
    "maintenance": ("research", "Researcher", "Re-researches a watched topic for changes"),
    "verification": ("verify", "Verifier", "Re-reads every cited source and gives each finding a verdict"),
    "recheck": ("verify", "Re-checker", "Checks a claim you challenged against its sources and newer ones"),
    "wiki_organize": ("organise", "Organiser", "Sorts claims into topics and finds gaps"),
    "topic_article": ("write", "Article writer", "Writes a page from claims; a fact checker reads it after"),
    "topic_banner": ("write", "Banner artist", "Draws a banner for a topic"),
    "fact_art": ("write", "Fact artist", "Draws a picture for each fact of the day"),
    "ask": ("ask", "Answerer", "Answers your questions: from reviewed claims, or openly with the web"),
    "converse": ("ask", "Conversation helper", "Sorts a conversation for Save this and proposes questions to go deeper"),
    "skill_author": ("skills", "Skill writer", "Turns claims into a skill you can run"),
    "eval_author": ("skills", "Test writer", "Writes test cases for a skill without seeing it"),
    "evaluation": ("skills", "Evaluator", "Runs a skill on its cases and grades blind"),
    "skill_apply": ("skills", "Skill runner", "Runs a skill on a real task"),
    "reflection": ("learn", "Reflector", "Reads your feedback and proposes what to change"),
}
SESSION_NAMES = {"lesson_check": "Fact checker", "verification": "Verifier", "claim_match": "Matcher",
                 "recheck": "Re-checker",
                 "topic_article": "Article writer", "topic_banner": "Banner artist", "ask": "Answerer",
                 "wiki_organize": "Organiser", "reflection": "Reflector", "eval_author": "Test writer",
                 "skill_author": "Skill writer"}
ROLE_ORDER = ["research", "verify", "organise", "write", "ask", "skills", "learn"]
ROLE_LABEL = {"research": "Researchers", "verify": "Verifiers", "organise": "Organiser", "write": "Writers",
              "ask": "Answerer", "skills": "Skills", "learn": "Reflection"}


def role_of(kind: str) -> dict[str, str]:
    key, name, what = ROLES.get(kind, ("other", kind.replace("_", " ").capitalize(), ""))
    return {"role": key, "agent": name, "what": what}


def _parse_input(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str):
        return {}
    try:
        v = json.loads(raw)
        return v if isinstance(v, dict) else {}
    except ValueError:  # truncated: pull the common fields out by pattern
        out = {}
        for k in ("query", "url", "prompt", "description", "subagent_type", "finding_id", "verdict"):
            m = re.search(rf'"{k}"\s*:\s*"((?:[^"\\]|\\.)*)', raw)
            if m:
                out[k] = m.group(1).encode().decode("unicode_escape", errors="ignore")
        return out


def short_url(url: str) -> str:
    try:
        u = urlparse(url)
    except ValueError:
        return url
    host = (u.netloc or "").removeprefix("www.")
    parts = [p for p in (u.path or "").split("/") if p][-2:]
    return host + ("".join(f" › {p}" for p in parts) if parts else "")


def _host(url: str) -> str:
    try:
        return (urlparse(url).netloc or "").lower().removeprefix("www.")
    except ValueError:
        return ""


def _helper_name(subagent_type: str | None) -> str:
    return (subagent_type or "helper").replace("-", " ").replace("_", " ").capitalize()


def _helpers_offered(agents: Any) -> list[str]:
    """Our own helper types among the agents a session was given (the CLI also lists its built-in ones)."""
    from intelligence.profiles import WORKERS

    names = [a if isinstance(a, str) else (a or {}).get("name") for a in agents or []]
    return [_helper_name(n) for n in names if n in WORKERS]


PAPER_HOSTS = ("doi.org", "pubmed.ncbi.nlm.nih.gov", "pmc.ncbi.nlm.nih.gov", "ncbi.nlm.nih.gov", "europepmc.org",
               "mdpi.com", "frontiersin.org", "sciencedirect.com", "springer.com", "nature.com", "wiley.com",
               "oup.com", "tandfonline.com", "sagepub.com", "plos.org", "biomedcentral.com", "pubs.acs.org",
               "pubs.rsc.org", "arxiv.org", "biorxiv.org", "medrxiv.org", "semanticscholar.org", "crossref.org",
               "jstor.org", "cell.com", "science.org", "pnas.org", "ajevonline.org", "agris.fao.org", "ingentaconnect.com")
_INSTITUTION = re.compile(r"(\.edu|\.gov|\.int|\.mil|\.edu\.[a-z]{2}|\.ac\.[a-z]{2}|\.gov\.[a-z]{2}|\.gouv\.fr|\.europa\.eu)$")
_INSTITUTION_HOSTS = ("csic.es", "uva.es", "unipi.it", "unito.it", "core.ac.uk", "hal.science")


def source_group(host: str, source_type: str | None = None) -> str:
    """Where a page comes from, coarse enough to colour by: paper, official (institutions, documentation) or web."""
    if source_type in ("peer_reviewed", "preprint"):
        return "paper"
    if source_type in ("primary_documentation", "independent_study"):
        return "official"
    if source_type in ("industry_opinion", "commercial", "community"):
        return "web"

    def on(hosts: tuple[str, ...]) -> bool:
        return any(host == h or host.endswith("." + h) for h in hosts)

    if on(PAPER_HOSTS):
        return "paper"
    if _INSTITUTION.search(host) or on(_INSTITUTION_HOSTS) or host.startswith(("developers.", "docs.")):
        return "official"
    return "web"


VERDICT_VERB = {"supported": "Held as written", "partially_supported": "Held in narrower wording",
                "unsupported": "Found no support for", "contradicted": "Found the source says otherwise",
                "source_unavailable": "Could not open the source for"}
_PLAN = re.compile(r"^[\s*_#>-]*plan\s*:[\s*_]*(.+)$", re.IGNORECASE | re.MULTILINE)
_TASK_ID = re.compile(r"task_id[\"\\]*\s*:\s*[\"\\]*([\w.-]+)")
STORY_EVENTS = ["job.started", "job.completed", "job.failed", "job.refused", "job.waiting_for_workers", "tool.started",
                "tool.completed", "tool.denied", "agent.text", "task.completed", "check.batch", "check.matched",
                "note.read"]


def job_story(conn: psycopg.Connection, job_id: UUID | str) -> dict[str, Any]:
    """A run as readable steps, oldest first, and the agents that took them. Every step is kept, so a finished run
    can be replayed. ``agents`` has one entry per agent in the order they started: the lead (or the only agent)
    first, then each helper under the name the lead gave it, with the stretches it spent waiting. ``notes`` are the
    owner's notes to the run, when each was read and what the agent said it would do about it."""
    job = conn.execute("SELECT * FROM research_job WHERE id = %s", (job_id,)).fetchone()
    if not job:
        return {}
    first = conn.execute("SELECT ts FROM job_event WHERE job_id = %s ORDER BY seq LIMIT 1", (job_id,)).fetchone()
    evs = conn.execute("SELECT seq, ts, type, agent, data FROM job_event WHERE job_id = %s AND type = ANY(%s) "
                       "ORDER BY seq", (job_id, STORY_EVENTS)).fetchall()
    known = {r["canonical_url"]: r for r in conn.execute(
        "SELECT canonical_url, source_type FROM source WHERE workspace_id = %s", (job["workspace_id"],))}
    titles = sources.titles(conn, job["workspace_id"])
    checked = {str(r["id"]): r["statement"] for r in conn.execute(
        "SELECT id, statement FROM finding WHERE job_id = %s", ((job["input"] or {}).get("parent_job_id"),))
    } if job["kind"] == "verification" else {}
    over = job["status"] not in ("queued", "running", "cancel_requested", "paused", "draft")
    base = role_of(job["kind"])
    t0 = first["ts"] if first else job["started_at"]
    said = {str(n["id"]): {"id": n["id"], "text": n["text"], "read_t": None, "with_request": False, "reply": None,
                           "t": max(0.0, (n["created_at"] - t0).total_seconds()) if t0 else 0.0,
                           "status": "missed" if over else "waiting"} for n in notes.of_job(conn, job_id)}
    answering: list[dict[str, Any]] = []  # notes the agent has read and not answered yet
    agents: dict[str, dict[str, Any]] = {}
    current = "main"  # the main session's agent: changes when another named session takes over
    steps: list[dict[str, Any]] = []
    by_tool: dict[str, dict[str, Any]] = {}
    plans: list[dict[str, Any]] = []
    counts = {"searches": 0, "reads": 0, "failed": 0, "knowledge": 0, "helpers": 0, "sessions": 0}
    offered: list[str] = []  # the helper types the lead's session could start
    domains: dict[str, int] = {}
    broke = False

    def add(key: str, name: str, role: str, t: float, brief: str = "") -> dict[str, Any]:
        taken = {a["name"] for a in agents.values()}
        unique, n = name, 2
        while unique in taken:
            unique, n = f"{name} {n}", n + 1
        agents[key] = {"id": key, "name": unique, "role": role, "brief": brief, "from": t, "to": None,
                       "status": "running", "waits": [], "task_ids": [], "findings": 0}
        return agents[key]

    def end(a: dict[str, Any], t: float, status: str) -> None:
        if a["waits"] and a["waits"][-1][1] is None:
            a["waits"][-1][1] = t
        a["to"], a["status"] = t, status

    for e in evs:
        d, sender = e["data"] or {}, e["agent"]
        t = (e["ts"] - t0).total_seconds() if t0 else 0
        step: dict[str, Any] | None = None
        if e["type"] == "job.started" and sender == "main":
            counts["sessions"] += 1
            offered = _helpers_offered(d.get("agents"))
            name = SESSION_NAMES.get(d.get("profile") or "", base["agent"])
            key = next((k for k, a in agents.items() if k.startswith("main") and a["role"] == name), None)
            if key is None:
                key = "main" if not agents else f"main:{name}"
                if key != "main":
                    end(agents[current], t, "completed")
                add(key, name, name, t, base["what"] if key == "main" else "")
                if key != "main":
                    step = {"verb": "Took over", "text": "", "kind": "session"}
            else:
                a = agents[key]
                if a["waits"] and a["waits"][-1][1] is None:
                    a["waits"][-1][1] = t
                a["to"], a["status"] = None, "running"
                if broke:
                    for h in agents.values():
                        if h["status"] == "running" and h is not a:
                            end(h, t, "stopped")
                    step = {"verb": "Started again", "text": "", "kind": "session"}
            current, broke = key, False
        who = current if sender == "main" else sender
        if who not in agents:
            add(who, base["agent"] if sender == "main" else "Helper", base["agent"] if sender == "main" else "Helper", t)
        me = agents[who]
        if e["type"] == "tool.started":
            tool = d.get("tool") or "tool"
            inp = _parse_input(d.get("input"))
            if tool == "WebSearch":
                counts["searches"] += 1
                step = {"verb": "Searched", "text": f"“{inp.get('query', '')}”", "kind": "search"}
            elif tool == "WebFetch":
                counts["reads"] += 1
                url = inp.get("url", "")
                host = _host(url)
                if host:
                    domains[host] = domains.get(host, 0) + 1
                src = known.get(repo.canonical_url(url)) if host else None
                key = sources.work_key(url)
                step = {"verb": "Read", "text": short_url(url), "url": url, "kind": "read", "host": host,
                        "key": key, "title": titles.get(key) or sources.work_label(key), "group": source_group(host, (src or {}).get("source_type")),
                        "detail": f"Asked: {inp['prompt'][:240]}" if inp.get("prompt") else None}
            elif tool.endswith("search_knowledge"):
                counts["knowledge"] += 1
                step = {"verb": "Checked your knowledge", "text": f"for “{inp.get('query', '')}”", "kind": "knowledge"}
            elif tool.endswith("recall_memories"):
                step = {"verb": "Recalled memories", "text": f"about “{inp.get('query', '')}”", "kind": "knowledge"}
            elif tool.endswith("get_principles"):
                step = {"verb": "Read the principles", "text": "", "kind": "knowledge"}
            elif tool.endswith("submit_findings"):
                tid = _TASK_ID.search(str(d.get("input") or ""))
                if tid and tid.group(1) not in me["task_ids"]:
                    me["task_ids"].append(tid.group(1))
                step = {"verb": "Submitted findings", "text": "for verification", "kind": "result"}
            elif tool.endswith("record_verdict"):
                fid, v = inp.get("finding_id"), inp.get("verdict") or ""
                step = {"verb": VERDICT_VERB.get(v, "Decided"), "kind": "verdict", "finding": fid, "verdict": v,
                        "text": repo.clip(checked.get(fid or "", ""), 180)}
            elif tool == "Agent":
                counts["helpers"] += 1
                role = _helper_name(inp.get("subagent_type"))
                name = (inp.get("description") or "").strip() or role
                h = add(d.get("tool_use_id") or f"helper-{counts['helpers']}", name, role, t)
                tid = _TASK_ID.search(str(d.get("input") or ""))
                if tid:
                    h["task_ids"].append(tid.group(1))
                step = {"verb": "Started a helper", "text": f"{role}: {h['name']}", "kind": "helper"}
            elif tool == "StructuredOutput":
                step = {"verb": "Handed in its result", "text": "", "kind": "result"}
            else:
                step = {"verb": "Used", "text": tool.replace("mcp__intelligence__", "").replace("_", " "),
                        "kind": "tool"}
            if step:
                step["tool"] = tool
            if step and d.get("tool_use_id"):
                by_tool[d["tool_use_id"]] = step
        elif e["type"] == "tool.completed":
            s = by_tool.get(d.get("tool_use_id") or "")
            if s:  # how much came back, what it began with, and how long it took
                if d.get("size") is not None:
                    s["size"] = d["size"]
                if d.get("head"):
                    s["got"] = d["head"]
                s["took"] = round(max(0.0, t - s.get("t", t)), 1)
            if s and d.get("is_error"):
                s["error"] = (d.get("preview") or "failed")[:200] if isinstance(d.get("preview"), str) else "failed"
                counts["failed"] += s["kind"] == "read"
        elif e["type"] == "agent.text" and (d.get("text") or "").strip():
            text = d["text"].strip()
            step = {"verb": "Wrote", "text": text[:1500], "kind": "note"}
            if sender == "main":
                reply = NOTE_LINE.match(text)
                if reply and answering:
                    answering.pop(0)["reply"] = reply.group(1).strip(" *_")
                plans += [{"t": t, "text": m.strip(" *_")} for m in _PLAN.findall(text)]
        elif e["type"] == "task.completed":
            fine = d.get("status") in ("completed", None)
            end(me, t, "completed" if fine else str(d.get("status")))
            step = {"verb": "Finished", "text": "", "kind": "done", "error": None if fine else d.get("status")}
            if not any(x["agent"] == who and x["kind"] == "note" for x in steps):
                step["text"] = (d.get("summary") or "")[:1500]
        elif e["type"] == "check.batch":
            n = len(d.get("findings") or [])
            step = {"verb": "Took on", "text": f"{n} finding{'' if n == 1 else 's'}", "kind": "batch",
                    "findings": d.get("findings") or []}
        elif e["type"] == "check.matched":
            parts = [f"{d[k]} {w}" for k, w in (("same", "already known"), ("updates", "updating a claim"),
                                                  ("new", "new")) if d.get(k)]
            step = {"verb": "Compared with your claims:", "text": ", ".join(parts) or "nothing to compare",
                    "kind": "knowledge"}
        elif e["type"] == "note.read" and (n := said.get(str(d.get("note_id")))):
            n.update(read_t=t, status="read", with_request=bool(d.get("with_request")))
            if not n["with_request"]:
                answering.append(n)
                if steps and steps[-1]["agent"] == who and steps[-1]["kind"] == "done":
                    steps.pop()  # it had finished, and went on because of the note
                me["to"], me["status"] = None, "running"
                if me["waits"] and me["waits"][-1][1] is None:
                    me["waits"][-1][1] = t
            step = {"verb": "Read your note", "text": f"“{n['text']}”", "kind": "owner"}
        elif e["type"] == "tool.denied":
            step = {"verb": "Was refused", "text": d.get("tool") or "", "kind": "tool", "error": "not permitted"}
        elif e["type"] == "job.waiting_for_workers":
            # The lead's session ended its turn only to wait: that was not the end of the run.
            if steps and steps[-1]["agent"] == who and steps[-1]["kind"] == "done":
                steps.pop()
            me["to"], me["status"] = None, "running"
            me["waits"].append([t, None])
            step = {"verb": "Waited", "text": "for its helpers", "kind": "wait"}
        elif e["type"] == "job.completed":
            end(me, t, "completed")
            step = {"verb": "Finished", "text": f"{d.get('num_turns') or '?'} turns", "kind": "done"}
        elif e["type"] in ("job.failed", "job.refused"):
            broke = True
            why = d.get("subtype") or d.get("reason") or "failed"
            end(me, t, "failed")
            step = {"verb": "Stopped", "text": why, "kind": "done", "error": why}
        if step:
            step.update(agent=who, who=me["name"], seq=e["seq"], ts=e["ts"], t=t)
            steps.append(step)
    last = (evs[-1]["ts"] - t0).total_seconds() if evs and t0 else 0
    if over:
        for a in agents.values():
            if a["to"] is None:
                end(a, last, "stopped" if job["status"] in ("cancelled", "failed") else "completed")
    if counts["helpers"] and "main" in agents:
        was, agents["main"]["name"] = agents["main"]["name"], "Lead"
        agents["main"]["brief"] = "Splits the question, then combines the answers"
        for s in steps:
            if s["agent"] == "main" and s["who"] == was:
                s["who"] = "Lead"
    owner = {tid: a for a in agents.values() for tid in a["task_ids"]}
    for r in conn.execute("SELECT b.task_id, count(f.id) AS n FROM finding_bundle b LEFT JOIN finding f "
                          "ON f.bundle_id = b.id AND f.duplicate_of IS NULL WHERE b.job_id = %s GROUP BY 1",
                          (job_id,)):
        a = owner.get(r["task_id"]) or agents.get("main")
        if a:
            a["findings"] += r["n"]
            if r["task_id"] not in a["task_ids"]:
                a["task_ids"].append(r["task_id"])
    return {"job": {k: job[k] for k in ("id", "kind", "title", "prompt", "status", "status_reason", "mode",
                                        "workspace_id", "created_at", "started_at", "finished_at",
                                        "notional_cost_usd", "parent_job_id", "live", "thread_id")},
            **base, "t0": t0, "duration": last, "agents": list(agents.values()), "plans": plans,
            "available": [n for n in offered if n not in {a["role"] for a in agents.values()}],
            "notes": list(said.values()), "steps": steps, "counts": counts,
            "domains": sorted(({"domain": k, "n": v} for k, v in domains.items()), key=lambda x: -x["n"])}


# --------------------------------------------------------------------------- claim trail

def claim_trail(conn: psycopg.Connection, claim_id: UUID | str) -> dict[str, Any] | None:
    from intelligence.services import flags, knowledge

    c = knowledge.get_claim(conn, claim_id)
    if not c:
        return None
    versions = c["versions"]
    first = versions[-1] if versions else None
    origin = None
    fid = next((v["derived_from_finding_id"] for v in reversed(versions) if v["derived_from_finding_id"]), None)
    if fid:
        f = conn.execute("SELECT * FROM finding WHERE id = %s", (fid,)).fetchone()
        ev = conn.execute(
            """SELECT e.locator, e.relation, e.excerpt, s.url, s.domain, s.source_type FROM finding_evidence e
               JOIN source s ON s.id = e.source_id WHERE e.finding_id = %s""", (fid,)).fetchall()
        rj = conn.execute("SELECT id, kind, mode, title, prompt, created_at, finished_at, notional_cost_usd, status "
                          "FROM research_job WHERE id = %s", (f["job_id"],)).fetchone()
        counts = conn.execute(
            """SELECT count(*) FILTER (WHERE data->>'tool' = 'WebSearch') AS searches,
                      count(*) FILTER (WHERE data->>'tool' = 'WebFetch') AS reads,
                      count(*) FILTER (WHERE data->>'tool' LIKE '%%search_knowledge') AS knowledge
               FROM job_event WHERE job_id = %s AND type = 'tool.started'""", (f["job_id"],)).fetchone()
        ver = f["verification"] or None
        vjob = None
        if ver and ver.get("job_id"):
            vjob = conn.execute("SELECT id, created_at, finished_at, status FROM research_job WHERE id = %s",
                                (ver["job_id"],)).fetchone()
        origin = {"finding": {"id": f["id"], "statement": f["statement"], "confidence": f["confidence"],
                              "review_status": f["review_status"], "review_note": f["review_note"]},
                  "evidence": ev, "research_job": rj, "counts": counts, "verification": ver,
                  "verification_job": vjob}
    topics = conn.execute(
        """SELECT t.id, t.title, t.kind, (a.id IS NOT NULL) AS has_lesson FROM claim_topic ct
           JOIN topic t ON t.id = ct.topic_id
           LEFT JOIN LATERAL (SELECT id FROM topic_article WHERE topic_id = t.id ORDER BY version DESC LIMIT 1) a
             ON true WHERE ct.claim_id = %s ORDER BY t.title""", (claim_id,)).fetchall()
    asks = []
    for j in conn.execute(
            """SELECT id, prompt, thread_id, created_at, input, output FROM research_job WHERE kind = 'ask'
               AND input::text LIKE %s ORDER BY created_at DESC LIMIT 40""", (f"%{claim_id}%",)):
        slim = (j["input"] or {}).get("claims") or []
        cited = (j["output"] or {}).get("cited") or []
        if any(1 <= n <= len(slim) and slim[n - 1]["claim_id"] == str(claim_id) for n in cited):
            asks.append({"job_id": j["id"], "question": j["prompt"], "thread_id": j["thread_id"],
                         "created_at": j["created_at"]})
    ws = conn.execute("SELECT id, name FROM workspace WHERE id = %s", (c["workspace_id"],)).fetchone()
    return {**c, "workspace": ws, "current": versions[0] if versions else None, "first": first,
            "origin": origin, "topics": topics, "asks": asks[:8], "flags": flags.for_claim(conn, claim_id),
            "open_flag": flags.open_by_claim(conn, [str(claim_id)]).get(str(claim_id))}


# --------------------------------------------------------------------------- engine room

RUN_COLS = """j.id, j.workspace_id, w.name AS workspace_name, j.kind, j.mode, j.title, j.status, j.status_reason,
              j.created_at, j.started_at, j.finished_at, j.notional_cost_usd, j.output, j.parent_job_id,
              j.thread_id, extract(epoch FROM coalesce(j.finished_at, now()) - j.started_at) AS took_s"""


def result_line(j: dict[str, Any]) -> str:
    o, k = j.get("output") or {}, j["kind"]
    if j["status"] in ("failed", "cancelled"):
        return (j.get("status_reason") or j["status"])[:140]
    if k in ("research", "maintenance") and "findings" in o:
        return f"{o['findings']} findings staged" + (f", {o['duplicates_marked']} duplicates" if o.get("duplicates_marked") else "")
    if k == "verification" and o.get("verdicts"):
        return ", ".join(f"{n} {v.replace('_', ' ')}" for v, n in o["verdicts"].items())
    if k == "recheck" and o.get("verdict"):
        return o["verdict"].replace("_", " ")
    if k == "topic_article" and o:
        ch = o.get("check") or {}
        return f"version {o.get('version', '?')} from {o.get('claims', '?')} claims" + (
            f", fact check fixed {ch['fixed']}" if ch.get("fixed") else ", fact check clean" if ch.get("status") == "checked" else "")
    if k == "topic_banner" and o.get("style"):
        return f"{o['style'].replace('-', ' ')} banner"
    if k == "fact_art" and o.get("style"):
        return f"{o['style'].replace('-', ' ')} picture"
    if k == "wiki_organize" and o:
        if "topics" not in o:  # the encyclopedia's organiser
            t = (o.get("top") or {}).get("tally") or {}
            moved = t.get("move", 0) + t.get("broader", 0) + t.get("rename", 0)
            return (f"{o.get('placed', 0)} claims placed" + (f", {o['new_pages']} new pages" if o.get("new_pages") else "")
                    + (f", top level regrouped ({moved})" if moved else ""))
        return f"{o.get('topics', '?')} topics, {o.get('assignments', '?')} claims placed, {o.get('gaps', 0)} gaps"
    if k == "ask" and o:
        return {"yes": "answered", "partly": "partly answered", "no": "could not answer"}.get(o.get("answerable"), "")
    return (j.get("status_reason") or "")[:140]


def _decorate(j: dict[str, Any]) -> dict[str, Any]:
    j = {**j, **role_of(j["kind"]), "result": result_line(j)}
    j.pop("output", None)
    return j


def runs(conn: psycopg.Connection, *, role: str | None = None, workspace_id: str | None = None,
         limit: int = 60) -> dict[str, Any]:
    kinds = [k for k, r in ROLES.items() if r[0] == role] if role else None
    rows = conn.execute(
        f"""SELECT {RUN_COLS} FROM research_job j JOIN workspace w ON w.id = j.workspace_id
            WHERE (%(kinds)s::text[] IS NULL OR j.kind = ANY(%(kinds)s))
              AND (%(ws)s::text IS NULL OR j.workspace_id = %(ws)s)
              AND j.status <> 'queued'  -- not run yet: the queue ("Up next") shows those
            ORDER BY j.status IN ('running', 'cancel_requested', 'verifying') DESC,
                     coalesce(j.started_at, j.created_at) DESC LIMIT %(lim)s""",
        {"kinds": kinds, "ws": workspace_id, "lim": limit}).fetchall()
    counts = {r["kind"]: r["n"] for r in conn.execute(
        "SELECT kind, count(*) n FROM research_job WHERE (%s::text IS NULL OR workspace_id = %s) AND status <> 'queued' "
        "GROUP BY kind", (workspace_id, workspace_id))}
    roles = []
    for key in ROLE_ORDER:
        ks = [k for k, r in ROLES.items() if r[0] == key]
        roles.append({"role": key, "label": ROLE_LABEL[key], "n": sum(counts.get(k, 0) for k in ks),
                      "agents": sorted({ROLES[k][1] for k in ks}), "what": ROLES[ks[0]][2] if len(ks) == 1 else
                      "; ".join(dict.fromkeys(ROLES[k][2] for k in ks))})
    return {"roles": roles, "runs": [_decorate(r) for r in rows], "total": sum(counts.values())}


def running(conn: psycopg.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        f"""SELECT {RUN_COLS}, j.live, j.input, j.prompt,
                   (SELECT count(*) FROM job_event e WHERE e.job_id = j.id AND e.type = 'tool.started') AS steps
            FROM research_job j JOIN workspace w ON w.id = j.workspace_id
            WHERE j.status IN ('running', 'cancel_requested') ORDER BY j.started_at""").fetchall()
    out = []
    for r in rows:
        live = r.pop("live") or None
        inp = r.pop("input") or {}
        r.pop("prompt", None)
        d = _decorate(r)
        if live and live.get("stage") in SESSION_NAMES:
            d["agent"] = SESSION_NAMES[live["stage"]]
        if inp.get("topic_id"):
            t = conn.execute("SELECT id, title FROM topic WHERE id = %s", (inp["topic_id"],)).fetchone()
            d["topic"] = t
        d["live"] = live
        if r["kind"] == "verification" and r["parent_job_id"]:  # counted as the check page counts
            n = conn.execute("SELECT count(verification) AS done, count(*) AS total FROM finding "
                             "WHERE job_id = %s AND duplicate_of IS NULL", (r["parent_job_id"],)).fetchone()
            d["progress"] = n if n["total"] else None
        elif r["kind"] == "evaluation" and inp.get("skill_id"):
            from intelligence.services import decision

            n = decision.progress(conn, r["id"], inp["skill_id"])
            d["progress"] = {**n, "doing": "Testing"} if n["total"] else None
        out.append(d)
    return out
