"""Ask: answer a question from reviewed claims only, with citations.

The API runs this inline (a question should not wait behind a long research job),
still gated by the RateLimitMonitor and recorded as a job of kind 'ask'. Retrieval
finds matching claims across workspaces, then answers from the best-matching
workspace alone: evidence is never mixed across workspaces. When nothing matches,
no session runs and the answer says so (and offers research).

Questions belong to a conversation (ask_thread). A follow-up stays in the thread's
workspace, retrieves with the earlier question for context, keeps the claims the
thread already cited, and the model states how it read the follow-up ("read_as").
"""

from __future__ import annotations

import re
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from intelligence.db import repo
from intelligence.jobs.context import Interrupted, JobContext, S, enum, obj, structured_profile
from intelligence.runtime import RateLimitMonitor
from intelligence.services import GateError

STOP = set("""a an and are as at be but by can could do does did for from has have how i if in into is it its
me my need needs no not of on or our should so than that the their them then there these this to under up us
was we what when where which who why will with would you your yes""".split())

ASK_SCHEMA = obj({
    "answerable": enum("yes", "partly", "no"),
    "answer_md": S,
    "cited": {"type": "array", "items": {"type": "integer"}},
    "research_prompt": S,
    "read_as": S,
    "follow_ups": {"type": "array", "items": S},
})

ASK_PROMPT = """Answer the owner's question using ONLY their reviewed knowledge below. Add no facts of your own.

Workspace: {ws_name}
{history}Question: {question}

Reviewed claims:
{claims}

- answer_md: 1–4 sentences, direct. If it is a yes/no question, start with "Yes." or "No." when the claims settle it.
  Cite claims as [n] right after the statement they support. Keep their limitations ("for merchant listings only").
- answerable: "yes" if the claims settle it, "partly" if they answer only part, "no" if they don't address it
  (then say in one sentence what is missing, without citations).
- cited: the claim numbers you cited.
- research_prompt: one research question that would fill what is missing (or deepen the answer).
- read_as: the question restated so it stands on its own (resolve "it", "that", "why?" from the conversation).
  For a first question that is already clear, repeat it.
- follow_ups: two or three short questions the owner might ask next that these claims could answer."""


def terms(question: str) -> list[str]:
    words = re.findall(r"[A-Za-z0-9][A-Za-z0-9\-]{2,}", question.lower())
    return list(dict.fromkeys(w for w in words if w not in STOP))[:12]


def retrieve(conn: psycopg.Connection, question: str, workspace_id: str | None = None,
             limit: int = 12) -> tuple[str | None, list[dict[str, Any]]]:
    words = terms(question)
    if not words:
        return workspace_id, []
    tq = " | ".join(f"{re.sub(r'[^a-z0-9]', '', w)}:*" for w in words if re.sub(r"[^a-z0-9]", "", w))
    rows = conn.execute(
        """WITH cur AS (SELECT DISTINCT ON (cv.claim_id) cv.*, c.workspace_id FROM claim_version cv
                        JOIN claim c ON c.id = cv.claim_id
                        WHERE %(ws)s::text IS NULL OR c.workspace_id = %(ws)s
                        ORDER BY cv.claim_id, cv.version DESC)
           SELECT claim_id, id AS version_id, statement, limitations, confidence, status, workspace_id,
                  ts_rank(tsv, to_tsquery('simple', %(tq)s)) + word_similarity(%(q)s, statement) AS score
           FROM cur WHERE status IN ('provisional', 'reviewed')
             AND (tsv @@ to_tsquery('simple', %(tq)s) OR word_similarity(%(q)s, statement) > 0.35)
           ORDER BY score DESC LIMIT 40""", {"ws": workspace_id, "tq": tq, "q": question}).fetchall()
    if not rows:
        return workspace_id, []
    ws = workspace_id or rows[0]["workspace_id"]
    return ws, [r for r in rows if r["workspace_id"] == ws][:limit]


CITE_RE = re.compile(r"\s*\[\d{1,3}\]")


def _history_text(history: list[dict[str, Any]]) -> str:
    if not history:
        return ""
    lines = ["Conversation so far (for context; answer only the new question):"]
    for t in history[-4:]:
        lines.append(f"- Owner asked: {t['question']}")
        if t.get("answer_md"):
            plain = CITE_RE.sub("", t["answer_md"])[:600]
            lines.append(f"  You answered: {plain}")
    return "\n".join(lines) + "\n\n"


async def ask(ctx: JobContext) -> tuple[str, str | None]:
    claims = ctx.job["input"]["claims"]
    prompt = ASK_PROMPT.format(
        ws_name=ctx.workspace["name"], question=ctx.job["prompt"],
        history=_history_text(ctx.job["input"].get("history") or []),
        claims="\n".join(f"[{i + 1}] {c['statement']}"
                         + (f" (limitations: {'; '.join(c['limitations'])})" if c.get("limitations") else "")
                         for i, c in enumerate(claims)))
    o = await ctx.session(prompt, structured_profile("ask", ASK_SCHEMA, max_turns=2, budget=0.5, effort="low"))
    ctx.ensure(o)
    a = o.result.structured_output or {}
    n = len(claims)
    body = re.sub(r"\[(\d{1,3})\]", lambda m: m.group(0) if 1 <= int(m.group(1)) <= n else "", a.get("answer_md") or "")
    cited = sorted({int(x) for x in re.findall(r"\[(\d{1,3})\]", body)})
    ups = [str(q).strip() for q in (a.get("follow_ups") or []) if str(q).strip()][:3]
    ctx.update(output={"answerable": a.get("answerable", "no"), "answer_md": body.strip(), "cited": cited,
                       "research_prompt": a.get("research_prompt") or "",
                       "read_as": (a.get("read_as") or "").strip(), "follow_ups": ups})
    return "completed", None


def _topic_for(conn: psycopg.Connection, ws: str, claim_ids: list[str]) -> dict[str, Any] | None:
    if not claim_ids:
        return None
    return conn.execute(
        """SELECT t.id, t.title FROM claim_topic ct JOIN topic t ON t.id = ct.topic_id
           WHERE t.workspace_id = %s AND ct.claim_id = ANY(%s::uuid[])
           GROUP BY t.id, t.title ORDER BY count(*) DESC, t.title LIMIT 1""", (ws, claim_ids)).fetchone()


# --------------------------------------------------------------------------- conversations

def _slim(c: dict[str, Any]) -> dict[str, Any]:
    return {"claim_id": str(c["claim_id"]), "version_id": str(c["version_id"]), "statement": c["statement"],
            "limitations": c["limitations"], "confidence": c["confidence"], "status": c["status"]}


def _current_claims(conn: psycopg.Connection, claim_ids: list[str]) -> list[dict[str, Any]]:
    """Current published version of each claim, in the given order (withdrawn ones drop out)."""
    if not claim_ids:
        return []
    rows = conn.execute(
        """SELECT DISTINCT ON (cv.claim_id) cv.claim_id, cv.id AS version_id, cv.statement, cv.limitations,
                  cv.confidence, cv.status
           FROM claim_version cv WHERE cv.claim_id = ANY(%s::uuid[])
           ORDER BY cv.claim_id, cv.version DESC""", (claim_ids,)).fetchall()
    by = {str(r["claim_id"]): r for r in rows if r["status"] in ("provisional", "reviewed")}
    return [by[i] for i in claim_ids if i in by]


def turn_view(conn: psycopg.Connection, job: dict[str, Any], flags: dict[str, dict] | None = None) -> dict[str, Any]:
    """One question and its answer, with citations resolved against the claims the turn was given."""
    inp, out = job.get("input") or {}, job.get("output") or {}
    slim = inp.get("claims") or []
    cites = [{"n": n, **slim[n - 1]} for n in out.get("cited") or [] if 1 <= n <= len(slim)]
    if flags:
        for c in cites:
            if c["claim_id"] in flags:
                c["flag"] = flags[c["claim_id"]]
    return {"job_id": job["id"], "question": job["prompt"], "status": job["status"],
            "status_reason": job.get("status_reason"), "created_at": job["created_at"],
            "answerable": out.get("answerable", "no"), "answer_md": out.get("answer_md") or "",
            "read_as": out.get("read_as") or "", "follow_ups": out.get("follow_ups") or [],
            "research_prompt": out.get("research_prompt") or "", "citations": cites,
            "claims_considered": inp.get("considered") or len(slim), "carried": inp.get("carried", 0),
            "topic": _topic_for(conn, job["workspace_id"], [c["claim_id"] for c in cites]),
            # Answers over the API (ask_api) add these; older answers have none of them.
            "mode": inp.get("mode") or "search", "kind": out.get("kind"), "view_md": out.get("view_md") or "",
            "missing": out.get("missing") or [], "open": out.get("open"), "challenge": out.get("challenge"), "pages": out.get("pages") or [],
            "effort": inp.get("effort"), "redo_of": inp.get("redo_of"),
            # Open conversations add these: where the answer's unchecked parts came from.
            "talk": inp.get("talk") or "knowledge", "web_sources": out.get("web_sources") or [],
            "notes_used": out.get("notes_used") or [],
            "searches": (job.get("usage") or {}).get("web_searches") or 0,
            "pages_read": len((out.get("shadow") or {}).get("pages_shown") or []),
            "explored": [t.get("label") for t in (out.get("shadow") or {}).get("tools") or [] if t.get("label")],
            "cost_usd": (job.get("usage") or {}).get("cost_usd") if (job.get("usage") or {}).get("via") == "api"
            else None}


def thread_turns(conn: psycopg.Connection, thread_id: Any) -> list[dict[str, Any]]:
    return conn.execute("SELECT * FROM research_job WHERE thread_id = %s AND kind = 'ask' ORDER BY created_at",
                        (thread_id,)).fetchall()


def open_flags(conn: psycopg.Connection, claim_ids: list[str]) -> dict[str, dict]:
    if not claim_ids:
        return {}
    rows = conn.execute("SELECT id, claim_id, kind, status FROM claim_flag WHERE status <> 'resolved' "
                        "AND claim_id = ANY(%s::uuid[])", (claim_ids,)).fetchall()
    return {str(r["claim_id"]): {"id": r["id"], "kind": r["kind"], "status": r["status"]} for r in rows}


def get_thread(conn: psycopg.Connection, thread_id: Any) -> dict[str, Any] | None:
    t = conn.execute("SELECT t.*, w.name AS workspace_name FROM ask_thread t LEFT JOIN workspace w "
                     "ON w.id = t.workspace_id WHERE t.id = %s AND t.deleted_at IS NULL", (thread_id,)).fetchone()
    if not t:
        return None
    jobs = thread_turns(conn, thread_id)
    ids = sorted({c["claim_id"] for j in jobs for c in (j.get("input") or {}).get("claims") or []})
    flags = open_flags(conn, ids)
    turns = [turn_view(conn, j, flags) for j in jobs]
    from intelligence.jobs import converse
    if t.get("stage_id"):
        from intelligence.jobs import quiz
        t = {**t, "quizzes": quiz.for_thread(conn, thread_id)}
    return {**t, "turns": [{**v, "researched": researched(conn, v)} for v in turns],
            "runs": converse.runs_from(conn, thread_id), "project": converse.project_of_thread(conn, thread_id)}


def researched(conn: psycopg.Connection, turn: dict[str, Any]) -> dict[str, Any] | None:
    """The research into what an answer was missing, if there is any: an answer is never rewritten, so it can't know.

    The same question counts wherever it was started. So does a close rewording of it (``same`` is then false),
    because the answers of one conversation often miss the same thing in slightly different words."""
    q = (turn["research_prompt"] or turn["question"]).strip()
    return conn.execute(
        """SELECT j.id, j.workspace_id, j.status, j.created_at, j.finished_at, btrim(j.prompt, %(space)s) = %(q)s AS same,
                  (SELECT count(DISTINCT f.claim_version_id) FROM finding f WHERE f.job_id = j.id) AS claims
           FROM research_job j
           WHERE j.kind = 'research' AND j.created_at > %(at)s AND j.status NOT IN ('draft', 'failed', 'cancelled')
             AND (btrim(j.prompt, %(space)s) = %(q)s OR similarity(j.prompt, %(q)s) >= 0.5)
           ORDER BY same DESC, j.status = 'published', j.created_at DESC LIMIT 1""",
        {"q": q, "at": turn["created_at"], "space": " \t\r\n"}).fetchone()


def list_threads(conn: psycopg.Connection, limit: int = 40) -> list[dict[str, Any]]:
    return conn.execute(
        """SELECT t.id, t.title, t.workspace_id, w.name AS workspace_name, t.created_at, t.updated_at, t.mode,
                  (SELECT count(*) FROM research_job j WHERE j.thread_id = t.id) AS turns,
                  (SELECT p.id FROM project p WHERE p.thread_id = t.id AND p.deleted_at IS NULL) AS project_id
           FROM ask_thread t LEFT JOIN workspace w ON w.id = t.workspace_id
           WHERE t.deleted_at IS NULL AND t.stage_id IS NULL ORDER BY t.updated_at DESC LIMIT %s""", (limit,)).fetchall()


def delete_thread(conn: psycopg.Connection, thread_id: Any) -> None:
    conn.execute("UPDATE ask_thread SET deleted_at = now() WHERE id = %s", (thread_id,))


async def answer(conn: psycopg.Connection, question: str, workspace_id: str | None = None,
                 thread_id: Any = None, effort: str | None = None, redo_of: Any = None, talk: str | None = None,
                 web: bool | None = None) -> dict[str, Any]:
    """Run an ask inline, as a new conversation or a follow-up in ``thread_id``.

    Returns the turn (question, answer, resolved citations) plus the thread it belongs to.

    With the Claude API set up, Ask answers from the whole encyclopedia over the API (ask_api). Without it, it falls
    back to this keyword search plus a Claude Code session on the subscription."""
    from intelligence.runtime import anthropic_api
    if anthropic_api.configured():
        from intelligence.jobs import ask_api
        return await ask_api.answer(conn, question, workspace_id, thread_id, effort, redo_of, talk, web)
    open_thread = thread_id and conn.execute("SELECT 1 FROM ask_thread WHERE id = %s AND mode = 'open'",
                                             (thread_id,)).fetchone()
    if talk == "open" or open_thread:
        raise GateError("Open conversations need the Claude API. Add a key (see Status) and ask again.")
    question = question.strip()
    if len(question) < (1 if thread_id else 3):  # a reply in a conversation can be "6" or "yes"
        raise GateError("ask a question of at least a few words" if not thread_id else "write something first")
    thread, history, carried_ids = None, [], []
    if thread_id:
        thread = conn.execute("SELECT * FROM ask_thread WHERE id = %s AND deleted_at IS NULL",
                              (thread_id,)).fetchone()
        if not thread:
            raise GateError("that conversation no longer exists")
        workspace_id = thread["workspace_id"] or workspace_id
        for j in thread_turns(conn, thread["id"]):
            v = turn_view(conn, j)
            history.append({"question": j["prompt"], "answer_md": v["answer_md"]})
            for c in v["citations"]:
                if c["claim_id"] not in carried_ids:
                    carried_ids.append(c["claim_id"])
    # A follow-up like "and for videos?" retrieves with the earlier question for context.
    query = question if not history else f"{question} {history[-1]['question']}"
    ws, found = retrieve(conn, query, workspace_id)
    carried = _current_claims(conn, carried_ids[-8:]) if ws and carried_ids else []
    seen, claims = set(), []
    for c in [*found, *carried]:
        if str(c["claim_id"]) not in seen:
            seen.add(str(c["claim_id"]))
            claims.append(c)
    claims = claims[:16]
    if thread is None:
        thread = conn.execute("INSERT INTO ask_thread (workspace_id, title) VALUES (%s,%s) RETURNING *",
                              (ws, question[:160])).fetchone()
    elif ws and not thread["workspace_id"]:
        conn.execute("UPDATE ask_thread SET workspace_id = %s WHERE id = %s", (ws, thread["id"]))
    conn.execute("UPDATE ask_thread SET updated_at = now() WHERE id = %s", (thread["id"],))
    slim = [_slim(c) for c in claims]
    found_ids = {str(c["claim_id"]) for c in found}
    inp = {"claims": slim, "history": history[-4:], "carried": sum(1 for c in slim if c["claim_id"] not in found_ids)}
    if not claims:
        # Nothing to answer from: record the turn without a session, so the conversation keeps it.
        out = {"answerable": "no", "answer_md": "Nothing in your reviewed knowledge matches this yet.",
               "cited": [], "research_prompt": question, "read_as": question, "follow_ups": []}
        job = conn.execute(
            """INSERT INTO research_job (workspace_id, prompt, kind, title, input, output, status, started_at,
                                         finished_at, attempts, locked_by, thread_id)
               VALUES (%s,%s,'ask',%s,%s,%s,'completed',now(),now(),0,'api',%s) RETURNING *""",
            (ws or _fallback_ws(conn), question, f"Ask: {question}"[:200], Jsonb(inp), Jsonb(out),
             thread["id"])).fetchone()
        return _result(conn, thread["id"], job)
    monitor = RateLimitMonitor(repo.PgRateLimitStore(conn))
    monitor.refresh()
    if monitor.blocked_until():
        raise GateError("Claude is rate limited right now; try again after the limit resets")
    job = conn.execute(
        """INSERT INTO research_job (workspace_id, prompt, kind, title, input, status, started_at, attempts,
                                     locked_by, thread_id)
           VALUES (%s,%s,'ask',%s,%s,'running',now(),1,'api',%s) RETURNING *""",
        (ws, question, f"Ask: {question}"[:200], Jsonb(inp), thread["id"])).fetchone()
    ctx = JobContext(conn, job, repo.get_workspace(conn, ws), monitor)
    try:
        await ask(ctx)
    except Interrupted as e:
        repo.update_job(conn, job["id"], status="failed" if e.status != "cancelled" else "cancelled",
                        status_reason=e.reason)
        conn.execute("UPDATE research_job SET finished_at = now() WHERE id = %s", (job["id"],))
        raise GateError(f"Could not answer: {e.reason}") from e
    conn.execute("UPDATE research_job SET status = 'completed', finished_at = now() WHERE id = %s", (job["id"],))
    done = repo.get_job(conn, job["id"])
    if not history and not workspace_id and not (done["output"] or {}).get("cited"):
        # Similar words are not the same subject: the conversation is free until an answer comes from somewhere.
        conn.execute("UPDATE ask_thread SET workspace_id = NULL WHERE id = %s", (thread["id"],))
    return _result(conn, thread["id"], done)


def _fallback_ws(conn: psycopg.Connection) -> str:
    """research_job needs a workspace to be stored at all. The conversation itself has none (see _result)."""
    row = conn.execute("SELECT id FROM workspace ORDER BY (config->>'rollout_order')::int NULLS LAST, name "
                       "LIMIT 1").fetchone()
    if not row:
        raise GateError("create a workspace first")
    return row["id"]


def _result(conn: psycopg.Connection, thread_id: Any, job: dict[str, Any]) -> dict[str, Any]:
    v = turn_view(conn, job, open_flags(conn, [c["claim_id"] for c in (job["input"] or {}).get("claims") or []]))
    ws = conn.execute("SELECT workspace_id FROM ask_thread WHERE id = %s", (thread_id,)).fetchone()["workspace_id"]
    return {**v, "thread_id": thread_id, "workspace_id": ws,
            "workspace_name": ((repo.get_workspace(conn, ws) if ws else None) or {}).get("name"), "job_id": job["id"]}
