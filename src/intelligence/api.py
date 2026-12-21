"""HTTP API (design §9). Local, single-owner: binds to 127.0.0.1 by default.

All writes go through the services, which enforce the governance rules
(publication gate, rationale required, workspace-scoped memory). Agents never
call this API; only the owner's UI does.
"""

from __future__ import annotations

import asyncio
import json
import sys
import threading
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from uuid import UUID

import psycopg
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response, StreamingResponse
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.staticfiles import StaticFiles
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool
from pydantic import BaseModel, Field

from intelligence import db
from intelligence.db import repo
from intelligence.jobs import ask_api
from intelligence.profiles import MODES
from intelligence.runtime import RateLimitMonitor, anthropic_api
from intelligence.seed import run_seed
from intelligence.services import (GateError, banner_styles, banners, decision, graph, inbox, knowledge, lessons, library,
                                   memory, notes, principles, reflections, skills, wiki)
from intelligence.services import skill_api
from intelligence.services import today as today_svc

WEB_DIST = Path(__file__).resolve().parents[2] / "web" / "dist"
TERMINAL = {"review_ready", "completed", "published", "cancelled", "failed"}
pool: ConnectionPool | None = None
# Set when the server is told to stop (see __main__.cmd_serve), so open live streams end by themselves within
# a second or two instead of being cancelled at the end of the graceful shutdown (an error on every restart).
STOPPING = threading.Event()


@asynccontextmanager
async def lifespan(app: FastAPI):
    global pool
    pool = ConnectionPool(db.dsn(), min_size=1, max_size=8, open=True,
                          kwargs={"autocommit": True, "row_factory": dict_row})
    with pool.connection() as c:
        db.migrate(c)
    _warm_search()
    yield
    pool.close()


def _warm_search() -> None:
    """Load the embedding model and bring the search index up to date in the background, so the first focused
    Ask doesn't wait for it. Only when Ask runs over the API and may search."""
    import threading
    from intelligence.jobs import ask_api
    if not anthropic_api.configured() or ask_api.mode_setting() == "whole":
        return

    def run() -> None:
        from intelligence.services import search
        try:
            assert pool is not None
            with pool.connection() as c:
                search.refresh(c)
        except Exception as e:  # the first Ask will try again and report it
            print(f"search index warmup failed: {e}", file=sys.stderr)

    threading.Thread(target=run, name="search-warmup", daemon=True).start()


app = FastAPI(title="Intelligence", lifespan=lifespan)
# Compress JSON and the built assets (Starlette leaves text/event-stream alone, so live output still streams).
app.add_middleware(GZipMiddleware, minimum_size=1024)


def conn():
    assert pool is not None
    with pool.connection() as c:
        yield c


Conn = Depends(conn)


@app.exception_handler(GateError)
async def gate_error(_: Request, e: GateError) -> JSONResponse:
    return JSONResponse(status_code=409, content={"detail": str(e), "reasons": getattr(e, "reasons", [])})


def must(row: Any, what: str = "not found") -> Any:
    if not row:
        raise HTTPException(404, what)
    return row


# =========================================================================== workspaces

@app.get("/api/workspaces")
def list_workspaces(c: psycopg.Connection = Conn):
    return c.execute(
        """SELECT w.*,
             (SELECT count(*) FROM research_job j WHERE j.workspace_id = w.id) AS jobs,
             (SELECT count(*) FROM claim x WHERE x.workspace_id = w.id) AS claims,
             (SELECT count(*) FROM skill s WHERE s.workspace_id = w.id) AS skills,
             (SELECT count(*) FROM inbox_item i WHERE i.workspace_id = w.id AND i.status = 'open') AS inbox
           FROM workspace w ORDER BY (w.config->>'rollout_order')::int NULLS LAST, w.name""").fetchall()


@app.get("/api/workspaces/{ws}")
def get_workspace(ws: str, c: psycopg.Connection = Conn):
    w = must(repo.get_workspace(c, ws))
    w["seed_context"] = c.execute("SELECT * FROM seed_context WHERE workspace_id = %s ORDER BY created_at",
                                  (ws,)).fetchall()
    return w


class ConfigPatch(BaseModel):
    config: dict[str, Any]


@app.patch("/api/workspaces/{ws}/config")
def patch_config(ws: str, body: ConfigPatch, c: psycopg.Connection = Conn):
    must(repo.get_workspace(c, ws))
    c.execute("UPDATE workspace SET config = config || %s, updated_at = now() WHERE id = %s", (Jsonb(body.config), ws))
    repo.audit(c, "owner", "workspace.config_changed", "workspace", ws, keys=list(body.config))
    return repo.get_workspace(c, ws)


@app.post("/api/seed")
def seed(c: psycopg.Connection = Conn):
    return run_seed(c)


class Consent(BaseModel):
    grant: bool


@app.post("/api/seed-context/{cid}/consent")
def consent(cid: UUID, body: Consent, c: psycopg.Connection = Conn):
    knowledge.decide_consent(c, cid, body.grant)
    return {"ok": True}


# =========================================================================== jobs

class NewJob(BaseModel):
    prompt: str = Field(min_length=3)
    mode: str = "auto"
    title: str | None = None


class Question(BaseModel):
    prompt: str = Field(min_length=3)
    mode: str = "auto"


@app.post("/api/research")
def start_research(body: Question, c: psycopg.Connection = Conn):
    """Research a question. It is filed in the encyclopedia, where the organiser places what it finds."""
    from intelligence.services import subjects
    if body.mode not in MODES:
        raise HTTPException(422, "unknown mode")
    return subjects.start(c, body.prompt.strip(), body.mode)


@app.post("/api/workspaces/{ws}/jobs")
def create_job(ws: str, body: NewJob, c: psycopg.Connection = Conn):
    must(repo.get_workspace(c, ws))
    if body.mode not in MODES:
        raise HTTPException(422, "unknown mode")
    return {"id": repo.enqueue_job(c, ws, body.prompt, mode=body.mode, title=body.title)}


@app.get("/api/jobs")
@app.get("/api/workspaces/{ws}/jobs")
def list_jobs(ws: str | None = None, kind: str | None = None, c: psycopg.Connection = Conn):
    return c.execute(
        """SELECT j.id, j.kind, j.title, j.mode, j.status, j.status_reason, j.created_at, j.finished_at,
                  j.notional_cost_usd, j.parent_job_id, w.id AS workspace_id, w.name AS workspace_name,
                  (SELECT count(*) FROM finding f WHERE f.job_id = j.id) AS findings,
                  (SELECT count(*) FROM finding f WHERE f.job_id = j.id AND f.review_status = 'staged'
                      AND f.duplicate_of IS NULL) AS pending,
                  (SELECT count(*) FROM finding f WHERE f.job_id = j.id AND f.duplicate_of IS NULL
                      AND f.verification IS NOT NULL) AS checked,
                  (SELECT count(*) FROM finding f WHERE f.job_id = j.id AND f.duplicate_of IS NULL
                      AND f.verification->>'verdict' IN ('supported', 'partially_supported')) AS held,
                  (SELECT count(*) FROM agent_task a WHERE a.job_id = j.id) AS helpers
           FROM research_job j LEFT JOIN ask_thread t ON t.id = j.thread_id
                -- A conversation that matched nothing belongs to no subject, whatever its rows had to be stored under.
                LEFT JOIN workspace w ON w.id = CASE WHEN t.id IS NULL THEN j.workspace_id ELSE t.workspace_id END
           WHERE (%(ws)s::text IS NULL OR w.id = %(ws)s) AND (%(kinds)s::text[] IS NULL OR j.kind = ANY(%(kinds)s))
           ORDER BY j.created_at DESC LIMIT 200""",
        {"ws": ws, "kinds": kind.split(",") if kind else None}).fetchall()


@app.get("/api/open-questions")
@app.get("/api/workspaces/{ws}/open-questions")
def open_questions(ws: str | None = None, limit: int = 12, c: psycopg.Connection = Conn):
    """Questions earlier research could not answer, newest first, without those already asked."""
    rows = c.execute(
        """SELECT q.text, j.id AS job_id, j.title, j.workspace_id, w.name AS workspace_name
           FROM finding_bundle b JOIN research_job j ON j.id = b.job_id JOIN workspace w ON w.id = j.workspace_id,
                unnest(b.open_questions) WITH ORDINALITY AS q(text, n)
           WHERE (%(ws)s::text IS NULL OR j.workspace_id = %(ws)s) AND NOT EXISTS (SELECT 1 FROM research_job a
                 WHERE a.kind = 'research' AND a.status NOT IN ('failed', 'cancelled')
                 AND lower(trim(a.prompt)) = lower(trim(q.text)))
           ORDER BY b.staged_at DESC, q.n""", {"ws": ws}).fetchall()
    seen: dict[str, Any] = {}
    for r in rows:
        seen.setdefault(r["text"].strip().lower(), {**r, "text": r["text"].strip()})
    return list(seen.values())[:max(1, min(limit, 50))]


@app.get("/api/jobs/{jid}")
def get_job(jid: UUID, c: psycopg.Connection = Conn):
    from intelligence.services import flags, sources, trail
    j = must(repo.get_job(c, jid))
    j["retry"] = _retry_of(c, jid, j["kind"])
    j["report"] = c.execute("SELECT * FROM report WHERE job_id = %s ORDER BY created_at DESC LIMIT 1",
                            (jid,)).fetchone()
    j["findings"] = c.execute(
        """SELECT f.*, b.task_id, v.claim_id,
                  coalesce((SELECT json_agg(json_build_object('url', s.url, 'title', s.title, 'domain', s.domain, 'source_type',
                      s.source_type, 'locator', e.locator, 'relation', e.relation, 'excerpt', e.excerpt))
                   FROM finding_evidence e JOIN source s ON s.id = e.source_id WHERE e.finding_id = f.id), '[]')
                   AS evidence
           FROM finding f JOIN finding_bundle b ON b.id = f.bundle_id
                LEFT JOIN claim_version v ON v.id = f.claim_version_id
           WHERE f.job_id = %s ORDER BY b.staged_at, f.ordinal""", (jid,)).fetchall()
    marked = flags.open_by_claim(c, [str(f["claim_id"]) for f in j["findings"] if f["claim_id"]])
    titles = sources.titles(c, j["workspace_id"]) if j["findings"] else {}
    for f in j["findings"]:
        f["flag"] = marked.get(str(f["claim_id"]))
        for e in f["evidence"]:
            e["key"] = sources.work_key(e["url"])
            e["title"] = e["title"] or titles.get(e["key"]) or sources.work_label(e["key"])
            e["group"] = trail.source_group(e["domain"] or "", e["source_type"])
    j["tasks"] = c.execute("SELECT * FROM agent_task WHERE job_id = %s ORDER BY started_at", (jid,)).fetchall()
    j["children"] = c.execute("SELECT id, kind, title, status FROM research_job WHERE parent_job_id = %s "
                              "ORDER BY created_at", (jid,)).fetchall()
    j["checks"] = c.execute("SELECT id, status, status_reason, created_at, started_at, finished_at, notional_cost_usd "
                            "FROM research_job WHERE kind = 'verification' AND input->>'parent_job_id' = %s "
                            "ORDER BY created_at", (str(jid),)).fetchall()
    j["bundles"] = c.execute("SELECT task_id, status, open_questions, coverage_gaps FROM finding_bundle "
                             "WHERE job_id = %s ORDER BY staged_at", (jid,)).fetchall()
    return j


@app.get("/api/jobs/{jid}/events")
def job_events(jid: UUID, after: int = 0, c: psycopg.Connection = Conn):
    return c.execute("SELECT seq, ts, type, agent, data FROM job_event WHERE job_id = %s AND seq > %s "
                     "ORDER BY seq LIMIT 2000", (jid, after)).fetchall()


@app.get("/api/jobs/{jid}/story")
def job_story(jid: UUID, c: psycopg.Connection = Conn):
    """A run as readable steps (who searched, read, wrote what), for watching or replaying it."""
    from intelligence.services import trail
    return must(trail.job_story(c, jid) or None)


@app.get("/api/claims/{cid}/trail")
def claim_trail(cid: UUID, c: psycopg.Connection = Conn):
    """How we know a claim: research run, source passage, independent verdict, decision, uses, challenges."""
    from intelligence.services import trail
    return must(trail.claim_trail(c, cid))


@app.get("/api/agents")
def agents(role: str | None = None, ws: str | None = None, limit: int = 60, c: psycopg.Connection = Conn):
    from intelligence.services import trail
    return trail.runs(c, role=role, workspace_id=ws, limit=min(limit, 200))


@app.get("/api/live")
def live_now(c: psycopg.Connection = Conn):
    """Agents running right now, with the tail of what each is writing."""
    from intelligence.services import trail
    return trail.running(c)


@app.get("/api/live/stream")
async def live_stream():
    """Server-sent snapshots of the running agents whenever their live output changes (LISTEN job_live)."""
    from intelligence.services import trail

    def snapshot() -> str:
        assert pool is not None
        with pool.connection() as sc:
            return json.dumps(trail.running(sc), default=str)

    async def gen():
        prev = None
        async with await psycopg.AsyncConnection.connect(db.dsn(), autocommit=True, row_factory=dict_row) as ac:
            await ac.execute("LISTEN job_live")
            await ac.execute("LISTEN job_event")
            idle = 0
            while not STOPPING.is_set():
                now = await asyncio.to_thread(snapshot)
                if now != prev:
                    prev = now
                    idle = 0
                    yield f"event: live\ndata: {now}\n\n"
                else:
                    idle += 1
                    if idle % 20 == 0:
                        yield ": keepalive\n\n"
                # Wake on a notification or every 1.5 s, at most ~3 snapshots a second.
                async for _ in ac.notifies(timeout=1.5, stop_after=1):
                    pass
                await asyncio.sleep(0.3)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/api/jobs/{jid}/stream")
async def job_stream(jid: UUID, after: int = 0):
    """Server-sent events: new job events as they are persisted (LISTEN job_event)."""

    async def wait_for_job_event(ac: psycopg.AsyncConnection, seconds: float) -> bool:
        """True once a notification for this job arrives, False after `seconds` without one.

        Each wait uses a fresh notifies() generator that is consumed to its end: the generator holds the
        connection lock while open, so leaving it with `break` would block every later query (the stream froze
        after its first event). Notifications that arrive between waits are kept in psycopg's backlog."""
        deadline = asyncio.get_running_loop().time() + seconds
        while (left := deadline - asyncio.get_running_loop().time()) > 0 and not STOPPING.is_set():
            mine = False
            async for n in ac.notifies(timeout=min(left, 1.0), stop_after=1):
                mine = mine or json.loads(n.payload).get("job_id") == str(jid)
            if mine:
                return True
        return False

    async def gen():
        last = after
        prev_status = None
        async with await psycopg.AsyncConnection.connect(db.dsn(), autocommit=True, row_factory=dict_row) as ac:
            await ac.execute("LISTEN job_event")
            while True:
                # Status first, then events: a job's final events are committed no later than its terminal
                # status, so this order never closes the stream before sending them.
                st = await (await ac.execute("SELECT status, status_reason FROM research_job WHERE id = %s",
                                             (jid,))).fetchone()
                cur = await ac.execute("SELECT seq, ts, type, agent, data FROM job_event WHERE job_id = %s "
                                       "AND seq > %s ORDER BY seq", (jid, last))
                for ev in await cur.fetchall():
                    last = ev["seq"]
                    yield f"id: {ev['seq']}\nevent: job\ndata: {json.dumps(ev, default=str)}\n\n"
                if st != prev_status:
                    prev_status = st
                    yield f"event: status\ndata: {json.dumps(st, default=str)}\n\n"
                if st is None or st["status"] in TERMINAL:
                    return
                if not await wait_for_job_event(ac, 15):
                    if STOPPING.is_set():
                        return  # the page reconnects once the server is back
                    yield ": keepalive\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/api/jobs/{jid}/cancel")
def cancel_job(jid: UUID, c: psycopg.Connection = Conn):
    return {"status": repo.request_cancel(c, jid)}


def _retry_of(c: psycopg.Connection, jid: UUID, kind: str) -> dict[str, Any] | None:
    """The run started by "Try again" on this one: one still on its way, else the newest."""
    return c.execute("SELECT id, status FROM research_job WHERE parent_job_id = %s AND kind = %s "
                     "ORDER BY status = ANY(%s) , created_at DESC LIMIT 1", (jid, kind, list(TERMINAL))).fetchone()


@app.post("/api/jobs/{jid}/retry")
def retry_job(jid: UUID, c: psycopg.Connection = Conn):
    j = must(repo.get_job(c, jid))
    if j["status"] not in ("failed", "cancelled"):
        raise HTTPException(409, "only failed or cancelled jobs can be retried")
    prev = _retry_of(c, jid, j["kind"])
    if prev and prev["status"] not in TERMINAL:  # a second click opens the retry already on its way
        return {"id": prev["id"], "existing": True}
    new = repo.enqueue_job(c, j["workspace_id"], j["prompt"], mode=j["mode"], title=j["title"], kind=j["kind"],
                           parent_job_id=jid, input=j["input"])
    notes.copy(c, jid, new)
    inbox.resolve(c, "job_failed", jid)  # dealt with: the retry carries on from here
    return {"id": new}


class NoteIn(BaseModel):
    text: str = Field(min_length=2, max_length=2000)


@app.post("/api/jobs/{jid}/notes")
def add_note(jid: UUID, body: NoteIn, c: psycopg.Connection = Conn):
    """A thought for a research run that is waiting or working. The agent reads it at its next step."""
    must(repo.get_job(c, jid))
    if len(body.text.strip()) < 2:
        raise HTTPException(422, "the note is empty")
    note = notes.add(c, jid, body.text)
    if not note:
        raise HTTPException(409, "this run no longer takes notes")
    return note


class FollowUp(BaseModel):
    prompt: str
    mode: str = "auto"


@app.post("/api/jobs/{jid}/follow-up")
def follow_up(jid: UUID, body: FollowUp, c: psycopg.Connection = Conn):
    j = must(repo.get_job(c, jid))
    rep = c.execute("SELECT body_md FROM report WHERE job_id = %s ORDER BY created_at DESC LIMIT 1",
                    (jid,)).fetchone()
    prompt = (f"Follow-up to an earlier research job ({j['title']}).\n\nEarlier report:\n"
              f"{(rep or {}).get('body_md', '(no report)')[:4000]}\n\nFollow-up request:\n{body.prompt}")
    return {"id": repo.enqueue_job(c, j["workspace_id"], prompt, mode=body.mode, parent_job_id=jid,
                                   title=f"Follow-up: {body.prompt[:100]}")}


@app.post("/api/jobs/{jid}/verify")
def verify_job(jid: UUID, c: psycopg.Connection = Conn):
    j = must(repo.get_job(c, jid))
    going = c.execute("SELECT id FROM research_job WHERE kind = 'verification' AND input->>'parent_job_id' = %s "
                      "AND status IN ('queued', 'running', 'paused', 'cancel_requested')", (str(jid),)).fetchone()
    if going:
        return {"id": going["id"]}
    if j["status"] == "review_ready":
        repo.update_job(c, jid, status="verifying")
    return {"id": repo.enqueue_job(c, j["workspace_id"], f"Verify findings of: {j['title']}", kind="verification",
                                   parent_job_id=jid, input={"parent_job_id": str(jid)},
                                   title=f"Verify: {j['title'][:100]}")}


@app.post("/api/jobs/{jid}/publish-verified")
def publish_verified(jid: UUID, c: psycopg.Connection = Conn):
    """Apply the verdict rule to a job's verified findings that are still staged (for jobs from before it)."""
    j = must(repo.get_job(c, jid))
    out = knowledge.auto_publish(c, jid)
    if not out["left_for_owner"] and j["status"] == "review_ready":
        repo.update_job(c, jid, status="published")
    return out


class ReportEdit(BaseModel):
    body_md: str


@app.put("/api/reports/{rid}")
def edit_report(rid: UUID, body: ReportEdit, c: psycopg.Connection = Conn):
    must(c.execute("UPDATE report SET body_md = %s, edited = true, updated_at = now() WHERE id = %s RETURNING id",
                   (body.body_md, rid)).fetchone())
    repo.audit(c, "owner", "report.edited", "report", rid)
    return {"ok": True}


# =========================================================================== findings & claims

class Accept(BaseModel):
    status: str = "reviewed"
    claim_id: UUID | None = None
    statement: str | None = None
    note: str = ""


@app.post("/api/findings/{fid}/accept")
def accept(fid: UUID, body: Accept, c: psycopg.Connection = Conn):
    return knowledge.accept_finding(c, fid, status=body.status, claim_id=body.claim_id, statement=body.statement,
                                    note=body.note)


class Reject(BaseModel):
    note: str = ""
    decision: str = "rejected"


@app.post("/api/findings/{fid}/reject")
def reject(fid: UUID, body: Reject, c: psycopg.Connection = Conn):
    knowledge.reject_finding(c, fid, note=body.note, decision=body.decision)
    return {"ok": True}


@app.get("/api/workspaces/{ws}/claims")
def claims(ws: str, q: str | None = None, all: bool = False, c: psycopg.Connection = Conn):
    return knowledge.list_claims(c, ws, q, include_inactive=all)


@app.get("/api/claims/{cid}")
def claim(cid: UUID, c: psycopg.Connection = Conn):
    return must(knowledge.get_claim(c, cid))


class Revise(BaseModel):
    statement: str = ""
    rationale: str
    status: str = "reviewed"
    withdraw: bool = False


class FlagIn(BaseModel):
    kind: str
    note: str = ""
    quote: str = ""
    topic_id: UUID | None = None
    recheck: bool = True


@app.post("/api/claims/{cid}/flags")
def flag_claim(cid: UUID, body: FlagIn, c: psycopg.Connection = Conn):
    """The owner challenges a claim: it is marked everywhere it shows, and a re-check starts."""
    from intelligence.services import flags
    return flags.create(c, cid, body.kind, note=body.note, quote=body.quote, topic_id=body.topic_id,
                        recheck=body.recheck)


@app.get("/api/claims/{cid}/flags")
def claim_flags(cid: UUID, c: psycopg.Connection = Conn):
    from intelligence.services import flags
    return flags.for_claim(c, cid)


@app.get("/api/flags")
def all_flags(ws: str | None = None, all: bool = False, c: psycopg.Connection = Conn):
    from intelligence.services import flags
    return flags.list_flags(c, ws, include_resolved=all)


class FlagResolve(BaseModel):
    action: str
    statement: str = ""
    note: str = ""


@app.post("/api/flags/{fid}/resolve")
def resolve_flag(fid: UUID, body: FlagResolve, c: psycopg.Connection = Conn):
    from intelligence.services import flags
    return flags.resolve(c, fid, body.action, statement=body.statement, note=body.note)


@app.post("/api/flags/{fid}/recheck")
def recheck_flag(fid: UUID, c: psycopg.Connection = Conn):
    from intelligence.services import flags
    return flags.view(c, flags.start_recheck(c, fid))


@app.post("/api/claims/{cid}/revise")
def revise(cid: UUID, body: Revise, c: psycopg.Connection = Conn):
    return {"version_id": knowledge.revise_claim(c, cid, statement=body.statement, rationale=body.rationale,
                                                 status=body.status, withdraw=body.withdraw)}


@app.get("/api/workspaces/{ws}/sources")
def sources(ws: str, c: psycopg.Connection = Conn):
    return c.execute(
        """SELECT s.*, (SELECT count(*) FROM evidence_link e WHERE e.source_id = s.id) AS claim_links,
                  (SELECT count(*) FROM finding_evidence e WHERE e.source_id = s.id) AS finding_links
           FROM source s WHERE s.workspace_id = %s ORDER BY s.first_seen_at DESC""", (ws,)).fetchall()


# =========================================================================== skills

@app.get("/api/workspaces/{ws}/skills")
def list_skills(ws: str, c: psycopg.Connection = Conn):
    return skills.list_skills(c, ws)


@app.get("/api/skills")
def skill_library(ws: str | None = None, q: str | None = None, c: psycopg.Connection = Conn):
    """The library: every skill (of one subject, or all), ranked by stars and use, with its pages. ``q`` searches."""
    return {"skills": library.library(c, ws or None, q), "auto": skills.auto_enabled(c, ws) if ws else True,
            "writing": c.execute(
                """SELECT j.id, j.title, j.status, j.status_reason, j.workspace_id, j.input->>'topic_id' AS topic_id
                   FROM research_job j
                   WHERE j.kind = 'skill_author' AND j.status IN ('queued','running','paused','cancel_requested')
                   AND (%(ws)s::text IS NULL OR j.workspace_id = %(ws)s) ORDER BY j.created_at""",
                {"ws": ws or None}).fetchall()}


@app.get("/api/skills/{sid}")
def get_skill(sid: UUID, c: psycopg.Connection = Conn):
    s = must(skills.get_skill(c, sid))
    threads = {(v["motivated_by"] or {}).get("from_thread") for v in s["versions"]} - {None}
    return {**s, "last_run": decision.last_run(c, sid), "proof": decision.proof(c, s["active_version_id"]),
            "pages": library.skill_pages(c, sid), "auto": skills.auto_enabled(c, s["workspace_id"]),
            "threads": c.execute("SELECT id, title, workspace_id FROM ask_thread WHERE id = ANY(%s::uuid[]) "
                                 "AND deleted_at IS NULL", (list(threads),)).fetchall() if threads else []}


class Favorite(BaseModel):
    on: bool = True


@app.post("/api/skills/{sid}/favorite")
def favorite_skill(sid: UUID, body: Favorite, c: psycopg.Connection = Conn):
    return {"favorite": skills.set_favorite(c, sid, body.on)}


class RetireIn(BaseModel):
    reason: str = Field(default="I don't use it.", min_length=2)


@app.post("/api/skills/{sid}/retire")
def retire_skill(sid: UUID, body: RetireIn, c: psycopg.Connection = Conn):
    skills.retire(c, sid, body.reason)
    return {"ok": True}


@app.post("/api/skills/{sid}/restore")
def restore_skill(sid: UUID, c: psycopg.Connection = Conn):
    skills.restore(c, sid)
    return {"ok": True}


@app.get("/api/skills/{sid}/decision")
def skill_decision(sid: UUID, c: psycopg.Connection = Conn):
    """The proposed version against the one in use: what changes, both reports and the test. Null if none is proposed."""
    must(c.execute("SELECT 1 FROM skill WHERE id = %s", (sid,)).fetchone())
    return decision.get(c, sid)


class Author(BaseModel):
    request: str = Field(min_length=5)
    claim_ids: list[str] = []
    force_create: bool = False
    independent_cases: bool = True


@app.post("/api/workspaces/{ws}/skills/author")
def author_skill(ws: str, body: Author, c: psycopg.Connection = Conn):
    must(repo.get_workspace(c, ws))
    return {"id": repo.enqueue_job(c, ws, body.request, kind="skill_author", title=f"Author skill: {body.request[:90]}",
                                   input=body.model_dump())}


class CaseIn(BaseModel):
    name: str
    kind: str = "representative"
    input: str
    must_include: list[str] = []
    must_not_include: list[str] = []
    rubric: list[str] = []
    critical: bool = False
    pass_threshold: float = 0.8
    synthetic: bool = True


@app.post("/api/skills/{sid}/cases")
def add_case(sid: UUID, body: CaseIn, c: psycopg.Connection = Conn):
    s = must(c.execute("SELECT * FROM skill WHERE id = %s", (sid,)).fetchone())
    return {"id": skills.add_case(c, s["workspace_id"], sid,
                                  {**body.model_dump(), "capability": (s["capabilities"] or [None])[0]},
                                  source="user")}


@app.delete("/api/skills/{sid}/cases/{case_id}")
def detach_case(sid: UUID, case_id: UUID, c: psycopg.Connection = Conn):
    c.execute("DELETE FROM skill_case WHERE skill_id = %s AND case_id = %s", (sid, case_id))
    repo.audit(c, "owner", "skill.case_detached", "skill", sid, case_id=str(case_id))
    return {"ok": True}


class GenCases(BaseModel):
    version_id: UUID
    n: int = 5


@app.post("/api/skills/{sid}/generate-cases")
def generate_cases(sid: UUID, body: GenCases, c: psycopg.Connection = Conn):
    s = must(c.execute("SELECT * FROM skill WHERE id = %s", (sid,)).fetchone())
    return {"id": repo.enqueue_job(c, s["workspace_id"], f"Independent test cases for {s['name']}",
                                   kind="eval_author", input={"skill_id": str(sid), "version_id": str(body.version_id),
                                                              "n": body.n})}


class Evaluate(BaseModel):
    trials: int = Field(1, ge=1, le=5)
    with_memory: bool = False


def _version(c, vid) -> dict:
    return must(c.execute("SELECT sv.*, s.workspace_id, s.name FROM skill_version sv JOIN skill s "
                          "ON s.id = sv.skill_id WHERE sv.id = %s", (vid,)).fetchone(), "version not found")


@app.post("/api/skill-versions/{vid}/evaluate")
def evaluate(vid: UUID, body: Evaluate, c: psycopg.Connection = Conn):
    v = _version(c, vid)
    if job := decision.live_test(c, vid):  # a second click or tab must not start the same test twice
        return {"id": job["id"]}
    return {"id": repo.enqueue_job(c, v["workspace_id"], f"Evaluate {v['name']} v{v['version']}", kind="evaluation",
                                   input={"subject_type": "skill_version", "subject_id": str(vid),
                                          "skill_id": str(v["skill_id"]), **body.model_dump()})}


@app.post("/api/skill-versions/{vid}/auto-decide")
def auto_decide(vid: UUID, c: psycopg.Connection = Conn):
    """Let a finished test decide (for a version tested before automatic skills were on)."""
    v = _version(c, vid)
    if not skills.auto_enabled(c, v["workspace_id"]):
        raise HTTPException(409, "automatic skills are off for this subject; decide yourself")
    out = skills.auto_decide(c, vid)
    if out is None:
        raise HTTPException(409, "this version is not waiting for a decision")
    return out


@app.get("/api/skill-versions/{vid}/gate")
def gate(vid: UUID, c: psycopg.Connection = Conn):
    return skills.publication_gate(c, vid)


class SkillReview(BaseModel):
    decision: str
    rationale: str
    scope: str | None = None
    alternatives: str = ""
    limitations: str = ""


@app.post("/api/skill-versions/{vid}/review")
def review_skill(vid: UUID, body: SkillReview, c: psycopg.Connection = Conn):
    return skills.review_version(c, vid, **body.model_dump())


class Rollback(BaseModel):
    to_version_id: UUID
    rationale: str


@app.post("/api/skills/{sid}/rollback")
def rollback(sid: UUID, body: Rollback, c: psycopg.Connection = Conn):
    skills.rollback(c, sid, body.to_version_id, body.rationale)
    return {"ok": True}


class Rationale(BaseModel):
    rationale: str


@app.post("/api/skill-versions/{vid}/deprecate")
def deprecate(vid: UUID, body: Rationale, c: psycopg.Connection = Conn):
    skills.deprecate(c, vid, body.rationale)
    return {"ok": True}


@app.get("/api/skill-versions/{vid}/export", response_class=PlainTextResponse)
def export(vid: UUID, c: psycopg.Connection = Conn):
    return skills.export_skill_md(c, vid)


class Apply(BaseModel):
    task: str = Field(min_length=3)
    use_memory: bool = True
    use_principles: bool = True


@app.post("/api/skills/{sid}/apply")
def apply_skill(sid: UUID, body: Apply, c: psycopg.Connection = Conn):
    s = must(c.execute("SELECT * FROM skill WHERE id = %s", (sid,)).fetchone())
    if not s["active_version_id"]:
        raise HTTPException(409, "the skill has no approved version yet")
    if s["retired_at"]:
        raise HTTPException(409, "the skill is retired; restore it to run it")
    return {"id": repo.enqueue_job(c, s["workspace_id"], body.task, kind="skill_apply", title=f"Apply {s['name']}",
                                   input={"skill_id": str(sid), "use_memory": body.use_memory,
                                          "use_principles": body.use_principles})}


# =========================================================================== API v1: skills for your own apps

API_V1 = {
    "about": "Skills from your Intelligence, for your own apps. Only skills in use are served, at the version in use.",
    "endpoints": {
        "GET /api/v1/skills?q=": "Skills in use, best first; q keeps those matching every word",
        "GET /api/v1/skills/{slug or id}": "One skill: steps, when to use it, its system prompt and the facts it rests on, read now",
        "GET /api/v1/skills/{slug or id}/SKILL.md": "The skill as a portable SKILL.md, with its facts as they stand now",
        "GET /api/v1/skills/{slug or id}/facts": "Only the facts, to check whether any changed",
        "POST /api/v1/skills/{slug or id}/run": "Run it here: {\"input\": \"...\", \"app\": \"my-app\"}; returns a run to poll",
        "GET /api/v1/runs/{id}": "A run: status, done, the output once done, and use_id to report how it went",
        "POST /api/v1/skills/{slug or id}/used": "Say your app used it after calling Claude itself: {\"app\": \"my-app\", \"version\": 1, \"input\": \"...\", \"output\": \"...\", \"outcome\": \"kept\"}; every field optional; outcome is kept, changed or dropped",
        "POST /api/v1/uses/{id}": "How a use or run went, said later: {\"outcome\": \"kept|changed|dropped\", \"note\": \"...\"}",
    },
}


def _base(request: Request) -> str:
    return str(request.base_url).rstrip("/")


def _v1(f, *a, **k):
    try:
        return f(*a, **k)
    except skill_api.NotFound as e:
        raise HTTPException(404, str(e)) from e
    except skill_api.BadRequest as e:
        raise HTTPException(422, str(e)) from e


@app.get("/api/v1")
def v1_index():
    return API_V1


@app.get("/api/v1/skills")
def v1_skills(request: Request, q: str | None = None, limit: int = 50, c: psycopg.Connection = Conn):
    return {"skills": skill_api.search(c, q, limit, _base(request))}


@app.get("/api/v1/skills/{ref}")
def v1_skill(ref: str, request: Request, c: psycopg.Connection = Conn):
    return _v1(skill_api.skill, c, ref, _base(request))


@app.get("/api/v1/skills/{ref}/SKILL.md", response_class=PlainTextResponse)
def v1_skill_md(ref: str, request: Request, c: psycopg.Connection = Conn):
    return PlainTextResponse(_v1(skill_api.skill_md, c, ref, _base(request)), media_type="text/markdown; charset=utf-8")


@app.get("/api/v1/skills/{ref}/facts")
def v1_facts(ref: str, request: Request, c: psycopg.Connection = Conn):
    s = _v1(skill_api.skill, c, ref, _base(request))
    return {"skill": s["slug"], "version": s["version"], "facts": s["facts"], "warnings": s["warnings"]}


class V1Run(BaseModel):
    input: str = Field(min_length=3, max_length=100_000)
    app: str | None = Field(default=None, max_length=80)
    use_memory: bool = True


@app.post("/api/v1/skills/{ref}/run", status_code=202)
def v1_run(ref: str, body: V1Run, c: psycopg.Connection = Conn):
    return _v1(skill_api.run, c, ref, body.input, app=body.app, use_memory=body.use_memory)


@app.get("/api/v1/runs/{rid}")
def v1_run_status(rid: UUID, c: psycopg.Connection = Conn):
    return _v1(skill_api.run_status, c, rid)


Outcome = Literal["kept", "changed", "dropped"]


class V1Used(BaseModel):
    app: str | None = Field(default=None, max_length=80)
    version: int | None = None
    input: str | None = Field(default=None, max_length=100_000)
    output: str | None = Field(default=None, max_length=400_000)
    model: str | None = Field(default=None, max_length=80)
    outcome: Outcome | None = None
    note: str | None = Field(default=None, max_length=20_000)


@app.post("/api/v1/skills/{ref}/used", status_code=201)
def v1_used(ref: str, body: V1Used, c: psycopg.Connection = Conn):
    return _v1(skill_api.used, c, ref, **body.model_dump())


class V1Outcome(BaseModel):
    outcome: Outcome
    note: str | None = Field(default=None, max_length=20_000)


@app.post("/api/v1/uses/{uid}")
def v1_outcome(uid: UUID, body: V1Outcome, c: psycopg.Connection = Conn):
    return _v1(skill_api.report, c, uid, body.outcome, body.note)


class Reflect(BaseModel):
    trigger: str = "manual"
    memory_ids: list[str] = []


class SkillEdit(BaseModel):
    name: str | None = None
    description: str | None = None
    instructions: str | None = None
    applicability: str | None = None
    exclusions: str | None = None
    inputs: str | None = None
    outputs: str | None = None


@app.post("/api/skills/{sid}/edit")
def skill_edit(sid: UUID, body: SkillEdit, c: psycopg.Connection = Conn):
    """The owner's own change: a new version, tested like any other."""
    fields = body.model_dump(exclude={"name"})
    return skills.edit(c, sid, fields, name=body.name)


class SkillChange(BaseModel):
    change: str = Field(min_length=5, max_length=2000)


@app.post("/api/skills/{sid}/change")
def skill_change(sid: UUID, body: SkillChange, c: psycopg.Connection = Conn):
    """Ask Claude to change the skill: it writes a new version, which is tested like any other."""
    return {"id": skills.ask_change(c, sid, body.change)}


class UseAnyway(BaseModel):
    rationale: str = ""


@app.post("/api/skill-versions/{vid}/use")
def skill_version_use(vid: UUID, body: UseAnyway, c: psycopg.Connection = Conn):
    """Put a version in use whatever its test said: the owner's call."""
    skills.use_anyway(c, vid, body.rationale)
    return {"ok": True}


@app.post("/api/skills/{sid}/reflect")
def reflect(sid: UUID, body: Reflect, c: psycopg.Connection = Conn):
    s = must(c.execute("SELECT * FROM skill WHERE id = %s", (sid,)).fetchone())
    if not body.memory_ids:
        item = c.execute("SELECT detail FROM inbox_item WHERE kind = 'reflection_suggested' AND object_id = %s "
                         "AND status = 'open'", (sid,)).fetchone()
        body.memory_ids = (item or {}).get("detail", {}).get("memory_ids", [])
    return {"id": repo.enqueue_job(c, s["workspace_id"], f"Reflect on {s['name']}: {body.trigger}", kind="reflection",
                                   title=f"Reflect: {s['name']}", input={"skill_id": str(sid), **body.model_dump()})}


@app.get("/api/eval-runs/{rid}")
def eval_run(rid: UUID, c: psycopg.Connection = Conn):
    r = must(c.execute("SELECT * FROM eval_run WHERE id = %s", (rid,)).fetchone())
    r["results"] = c.execute(
        """SELECT er.*, ec.name AS case_name, ec.kind AS case_kind, ec.critical, ec.source AS case_source,
                  ec.input AS case_input
           FROM eval_result er JOIN eval_case ec ON ec.id = er.case_id WHERE er.run_id = %s
           ORDER BY ec.name, er.variant, er.trial""", (rid,)).fetchall()
    return r


class FeedbackIn(BaseModel):
    verdict: str
    rating: int | None = Field(None, ge=1, le=5)
    correction: str = ""
    comment: str = ""


@app.post("/api/executions/{eid}/feedback")
def feedback(eid: UUID, body: FeedbackIn, c: psycopg.Connection = Conn):
    if body.verdict not in ("accepted", "corrected", "rejected"):
        raise HTTPException(422, "verdict must be accepted, corrected or rejected")
    return memory.record_feedback(c, eid, **body.model_dump())


@app.get("/api/executions/{eid}")
def execution(eid: UUID, c: psycopg.Connection = Conn):
    e = must(c.execute("SELECT * FROM skill_execution WHERE id = %s", (eid,)).fetchone())
    e["feedback"] = c.execute("SELECT * FROM feedback WHERE execution_id = %s ORDER BY created_at", (eid,)).fetchall()
    return e


# =========================================================================== memory

@app.get("/api/workspaces/{ws}/memories")
def memories(ws: str, q: str | None = None, c: psycopg.Connection = Conn):
    return memory.list_memories(c, ws, q)


class MemoryIn(BaseModel):
    title: str
    task_intent: str = ""
    observation: str = ""
    outcome: str = ""
    feedback: str = ""
    provenance: str = "user_reported"


@app.post("/api/workspaces/{ws}/memories")
def create_memory(ws: str, body: MemoryIn, c: psycopg.Connection = Conn):
    if body.provenance not in ("user_reported", "synthetic", "observed"):
        raise HTTPException(422, "bad provenance")
    return {"id": memory.create(c, ws, **body.model_dump())}


class MemoryPatch(BaseModel):
    title: str | None = None
    task_intent: str | None = None
    observation: str | None = None
    outcome: str | None = None
    feedback: str | None = None


@app.patch("/api/memories/{mid}")
def correct_memory(mid: UUID, body: MemoryPatch, c: psycopg.Connection = Conn):
    return {"id": memory.correct(c, mid, body.model_dump(exclude_none=True))}


@app.delete("/api/memories/{mid}")
def delete_memory(mid: UUID, c: psycopg.Connection = Conn):
    memory.delete(c, mid)
    return {"ok": True}


# =========================================================================== decisions, reflections, wisdom

@app.get("/api/workspaces/{ws}/decisions")
def decisions(ws: str, c: psycopg.Connection = Conn):
    return c.execute(
        """SELECT d.*, coalesce(s.name, left(cv.statement, 120)) AS object_name FROM change_decision d
           LEFT JOIN skill s ON s.id = d.object_id
           LEFT JOIN LATERAL (SELECT statement FROM claim_version WHERE claim_id = d.object_id
                              ORDER BY version DESC LIMIT 1) cv ON true
           WHERE d.workspace_id = %s OR (d.workspace_id IS NULL AND d.object_type = 'principle')
           ORDER BY d.decided_at DESC LIMIT 300""", (ws,)).fetchall()


@app.get("/api/workspaces/{ws}/reflections")
def list_reflections(ws: str, c: psycopg.Connection = Conn):
    return reflections.list_reflections(c, ws)


@app.get("/api/reflections/{rid}")
def get_reflection(rid: UUID, c: psycopg.Connection = Conn):
    return reflections.get(c, rid)


class Act(BaseModel):
    action: str
    rationale: str
    instructions: str | None = None
    principle_scope: str = "workspace"


@app.post("/api/reflections/{rid}/act")
def act(rid: UUID, body: Act, c: psycopg.Connection = Conn):
    return reflections.act(c, rid, body.action, rationale=body.rationale, instructions=body.instructions,
                           principle_scope=body.principle_scope)


@app.get("/api/principles")
def list_principles(workspace: str | None = None, c: psycopg.Connection = Conn):
    return principles.list_principles(c, workspace)


class PrincipleIn(BaseModel):
    workspace_id: str | None
    statement: str
    triggering_conditions: str = ""
    recommended_judgment: str = ""
    exceptions: str = ""
    rationale: str = ""


@app.post("/api/principles")
def propose_principle(body: PrincipleIn, c: psycopg.Connection = Conn):
    d = body.model_dump()
    return principles.propose(c, workspace_id=d.pop("workspace_id"), spec=d)


class Experiment(BaseModel):
    skill_id: UUID
    trials: int = Field(1, ge=1, le=5)


@app.post("/api/principle-versions/{pvid}/experiment")
def experiment(pvid: UUID, body: Experiment, c: psycopg.Connection = Conn):
    s = must(c.execute("SELECT * FROM skill WHERE id = %s", (body.skill_id,)).fetchone())
    must(c.execute("SELECT 1 FROM principle_version WHERE id = %s", (pvid,)).fetchone())
    return {"id": repo.enqueue_job(c, s["workspace_id"], f"Principle experiment on {s['name']}", kind="evaluation",
                                   input={"subject_type": "principle_version", "subject_id": str(pvid),
                                          "skill_id": str(body.skill_id), "trials": body.trials})}


class PrincipleReview(BaseModel):
    decision: str
    rationale: str
    scope_note: str = ""


@app.post("/api/principle-versions/{pvid}/review")
def review_principle(pvid: UUID, body: PrincipleReview, c: psycopg.Connection = Conn):
    return principles.review(c, pvid, **body.model_dump())


# =========================================================================== inbox, graph, search, status

@app.get("/api/inbox")
def get_inbox(workspace: str | None = None, c: psycopg.Connection = Conn):
    return _open_items(c, workspace)


def _open_items(c: psycopg.Connection, workspace: str | None = None) -> list[dict[str, Any]]:
    """Open items; a skill decision is worded as its question, with where its test stands now."""
    out = []
    for i in inbox.list_open(c, workspace):
        text = i["object_type"] == "skill_version" and decision.inbox_text(c, i["object_id"])
        out.append({**i, "title": text[0], "detail": {**i["detail"], "reason": text[1]}} if text else i)
    return out


@app.post("/api/inbox/{iid}/dismiss")
def dismiss(iid: UUID, c: psycopg.Connection = Conn):
    inbox.resolve_id(c, iid, "dismissed")
    return {"ok": True}


# =========================================================================== home & ask

class AskIn(BaseModel):
    q: str
    workspace_id: str | None = None
    thread_id: UUID | None = None
    effort: str | None = None
    redo_of: UUID | None = None
    talk: str | None = None   # a new conversation: "knowledge" (claims only) or "open"
    web: bool | None = None   # an open conversation may search the web


@app.post("/api/ask")
async def ask_question(body: AskIn, c: psycopg.Connection = Conn):
    """Ask a question: a new conversation, or a follow-up when thread_id is given."""
    from intelligence.jobs.ask import answer
    return await answer(c, body.q, body.workspace_id, body.thread_id, body.effort, body.redo_of, body.talk, body.web)


_ASKING: set[asyncio.Task[None]] = set()  # answers being written, kept until done even if their page went away


@app.post("/api/ask/stream")
async def ask_stream(body: AskIn):
    """Ask, as server-sent events: each step as it happens (step), the answer's text as Claude writes it (text),
    then the finished turn, as /api/ask returns it (done), or why it failed (error). The answer runs to the end and
    is saved even when the page stops listening."""
    from fastapi.encoders import jsonable_encoder
    from intelligence.jobs.ask import answer
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

    def emit(ev: dict[str, Any]) -> None:
        loop.call_soon_threadsafe(queue.put_nowait, ev)

    async def work() -> None:
        ask_api.PROGRESS.set(emit)  # this task's own context: other requests don't see it
        try:
            assert pool is not None
            with pool.connection() as c:
                r = await answer(c, body.q, body.workspace_id, body.thread_id, body.effort, body.redo_of, body.talk,
                                 body.web)
            emit({"type": "done", "turn": jsonable_encoder(r)})
        except GateError as e:
            emit({"type": "error", "detail": str(e), "reasons": getattr(e, "reasons", [])})
        except Exception as e:  # noqa: BLE001  (the page must hear why, whatever it was)
            print(f"ask stream failed: {type(e).__name__}: {e}", file=sys.stderr)
            emit({"type": "error", "detail": f"Ask failed: {type(e).__name__}: {e}"})

    task = asyncio.create_task(work())
    _ASKING.add(task)
    task.add_done_callback(_ASKING.discard)

    async def gen():
        while True:
            try:
                ev = await asyncio.wait_for(queue.get(), 15)
            except TimeoutError:
                if STOPPING.is_set():
                    return
                yield ": keepalive\n\n"
                continue
            yield f"data: {json.dumps(ev, default=str)}\n\n"
            if ev["type"] in ("done", "error"):
                return

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


class ThreadPatch(BaseModel):
    web: bool | None = None
    mode: str | None = None


@app.patch("/api/threads/{tid}")
def thread_patch(tid: UUID, body: ThreadPatch, c: psycopg.Connection = Conn):
    """Turn the web on or off for a conversation, or switch how it answers from the next question on."""
    if body.mode is not None and body.mode not in ("knowledge", "open"):
        raise HTTPException(422, "a conversation is either knowledge or open")
    return must(c.execute("""UPDATE ask_thread SET web = coalesce(%s, web), mode = coalesce(%s, mode)
                             WHERE id = %s AND deleted_at IS NULL RETURNING id, mode, web""",
                          (body.web, body.mode, tid)).fetchone(), "conversation not found")


class EffortIn(BaseModel):
    effort: str | None = None
    hint: str = Field(default="", max_length=2000)


@app.post("/api/threads/{tid}/save")
async def thread_save(tid: UUID, body: EffortIn, c: psycopg.Connection = Conn):
    """Save this: the conversation's project, the owner's notes, and facts sent to be checked."""
    from intelligence.jobs import converse
    return await converse.save(c, tid, body.effort or "medium")


@app.post("/api/threads/{tid}/skill")
async def thread_skill(tid: UUID, body: EffortIn, c: psycopg.Connection = Conn):
    """Make this a skill: the conversation's procedure; its facts are checked into the encyclopedia first."""
    from intelligence.jobs import converse
    return await converse.make_skill(c, tid, body.effort or "medium")


@app.post("/api/threads/{tid}/deeper/questions")
async def thread_deeper_questions(tid: UUID, body: EffortIn, c: psycopg.Connection = Conn):
    """Dive deeper, first step: research questions from the conversation, with its brief."""
    from intelligence.jobs import converse
    return await converse.deeper_questions(c, tid, body.hint, body.effort or "medium")


class DeeperIn(BaseModel):
    prompt: str = Field(min_length=8, max_length=4000)
    mode: str = "auto"


@app.post("/api/threads/{tid}/deeper")
async def thread_deeper(tid: UUID, body: DeeperIn, c: psycopg.Connection = Conn):
    """Dive deeper: start the research the owner picked, with the conversation's brief."""
    from intelligence.jobs import converse
    return await converse.deeper_start(c, tid, body.prompt, body.mode)


@app.post("/api/threads/{tid}/seen")
def thread_seen(tid: UUID, c: psycopg.Connection = Conn):
    """The conversation's finished reports were seen: their items leave Today."""
    from intelligence.jobs import converse
    return {"resolved": converse.seen(c, tid)}


@app.get("/api/projects")
def projects(c: psycopg.Connection = Conn):
    from intelligence.jobs import converse
    return converse.list_projects(c)


@app.get("/api/projects/{pid}")
def project(pid: UUID, c: psycopg.Connection = Conn):
    from intelligence.jobs import converse
    return must(converse.get_project(c, pid), "project not found")


class ProjectPatch(BaseModel):
    title: str | None = Field(default=None, max_length=160)
    body_md: str | None = None
    status: str | None = Field(default=None, max_length=300)


@app.patch("/api/projects/{pid}")
def project_patch(pid: UUID, body: ProjectPatch, c: psycopg.Connection = Conn):
    from intelligence.jobs import converse
    return converse.update_project(c, pid, body.title, body.body_md, body.status)


class StageIn(BaseModel):
    state: str


@app.post("/api/projects/{pid}/stages/{sid}")
def project_stage(pid: UUID, sid: UUID, body: StageIn, c: psycopg.Connection = Conn):
    """Move a stage of a learning plan (later, now, done). The current stage and the one after it get their pages
    researched."""
    from intelligence.jobs import converse
    converse.set_stage(c, pid, sid, body.state)
    return must(converse.get_project(c, pid), "project not found")


@app.post("/api/projects/{pid}/stages/{sid}/build")
def project_stage_build(pid: UUID, sid: UUID, c: psycopg.Connection = Conn):
    """Research one stage's pages now, or again after a run that failed."""
    from intelligence.jobs import converse
    converse.build_stage(c, pid, sid)
    return must(converse.get_project(c, pid), "project not found")


@app.post("/api/projects/{pid}/stages/{sid}/lesson")
def project_stage_lesson(pid: UUID, sid: UUID, c: psycopg.Connection = Conn):
    """The stage's lesson, a conversation of its own: made the first time it is opened. Ask in it with /api/ask."""
    from intelligence.jobs import lesson
    return lesson.open_lesson(c, pid, sid)


@app.post("/api/projects/{pid}/stages/{sid}/finish")
async def project_stage_finish(pid: UUID, sid: UUID, c: psycopg.Connection = Conn):
    """Mark a stage done: what its lesson taught is kept with the stage for the next lessons, and the next stage
    becomes current."""
    from intelligence.jobs import converse, lesson
    r = await lesson.finish(c, pid, sid)
    return {**must(converse.get_project(c, pid), "project not found"), "finished": r}


class QuizIn(BaseModel):
    scope: str = "so_far"          # so_far, stage or retry
    retry_of: UUID | None = None   # for a retry: the quiz whose missed questions to retry
    effort: str | None = None


class QuizAnswerIn(BaseModel):
    choices: list[int] | None = None
    text: str | None = None
    by_claude: bool = False   # a typed number or formula the app can't read: Claude marks it instead


@app.post("/api/threads/{tid}/quiz")
async def lesson_quiz(tid: UUID, body: QuizIn, c: psycopg.Connection = Conn):
    """A quiz in a stage's lesson: on what it has taught so far, on the whole stage, or a retry of missed questions.
    The right answers stay on the server until each question is answered."""
    from intelligence.jobs import quiz
    return await quiz.make(c, tid, body.scope, body.retry_of, body.effort)


@app.post("/api/quiz-questions/{qid}/answer")
async def quiz_answer(qid: UUID, body: QuizAnswerIn, c: psycopg.Connection = Conn):
    """Answer one question: marked at once (a written answer by Claude, at low effort). Returns the whole quiz."""
    from intelligence.jobs import quiz
    return await quiz.answer(c, qid, body.choices, body.text, by_claude=body.by_claude)


@app.post("/api/quizzes/{zid}/finish")
def quiz_finish(zid: UUID, c: psycopg.Connection = Conn):
    """Finish a quiz with questions left: they count as skipped, and their answers are shown."""
    from intelligence.jobs import quiz
    return quiz.finish(c, zid)


@app.delete("/api/quizzes/{zid}")
def quiz_hide(zid: UUID, c: psycopg.Connection = Conn):
    """Take a quiz out of the lesson. It is kept, hidden, not deleted."""
    from intelligence.jobs import quiz
    quiz.hide(c, zid)
    return {"ok": True}


@app.delete("/api/projects/{pid}")
def project_delete(pid: UUID, c: psycopg.Connection = Conn):
    from intelligence.jobs import converse
    converse.delete_project(c, pid)
    return {"ok": True}


class FadeIn(BaseModel):
    faded: bool = True


@app.post("/api/notes/{nid}/keep")
def note_keep(nid: UUID, c: psycopg.Connection = Conn):
    """A note Save this inferred is the owner's view after all."""
    from intelligence.jobs import converse
    return converse.keep_note(c, nid)


@app.post("/api/notes/{nid}/fade")
def note_fade(nid: UUID, body: FadeIn, c: psycopg.Connection = Conn):
    """A note that no longer holds fades: kept, but Ask stops using it. faded=false brings it back."""
    from intelligence.jobs import converse
    return converse.fade_note(c, nid, body.faded)


@app.get("/api/threads")
def threads(c: psycopg.Connection = Conn):
    from intelligence.jobs.ask import list_threads
    return list_threads(c)


@app.get("/api/threads/{tid}")
def thread(tid: UUID, c: psycopg.Connection = Conn):
    from intelligence.jobs.ask import get_thread
    t = get_thread(c, tid)
    if not t:
        raise HTTPException(404, "conversation not found")
    return t


@app.delete("/api/threads/{tid}")
def thread_delete(tid: UUID, c: psycopg.Connection = Conn):
    from intelligence.jobs.ask import delete_thread
    delete_thread(c, tid)
    return {"ok": True}


@app.get("/api/search")
def search_all(q: str, c: psycopg.Connection = Conn):
    """Quick matches across every workspace (topics first), for the ask bar."""
    out: list[dict[str, Any]] = []
    for w in c.execute("SELECT id, name FROM workspace ORDER BY (config->>'rollout_order')::int NULLS LAST, name"):
        for r in graph.search(c, w["id"], q):
            if r["type"] in ("topic", "claim", "skill"):
                out.append({**r, "workspace_id": w["id"], "workspace_name": w["name"]})
    # Saved projects and notes, found by their words.
    like = f"%{q.strip()}%"
    if len(q.strip()) >= 2:
        for p in c.execute("""SELECT p.id, p.title, p.summary, p.workspace_id, w.name AS workspace_name FROM project p
                              LEFT JOIN workspace w ON w.id = p.workspace_id
                              WHERE p.deleted_at IS NULL AND (p.title ILIKE %s OR p.summary ILIKE %s OR p.body_md ILIKE %s)
                              ORDER BY p.updated_at DESC LIMIT 3""", (like, like, like)):
            out.append({"type": "project", "id": p["id"], "label": p["title"], "detail": p["summary"],
                        "workspace_id": p["workspace_id"], "workspace_name": p["workspace_name"]})
    rank = {"project": 0, "topic": 1, "skill": 2, "claim": 3}
    return sorted(out, key=lambda r: rank[r["type"]])[:8]


def _insight(c: psycopg.Connection, w: dict[str, Any]) -> dict[str, Any]:
    ws = w["id"]
    staged = c.execute(
        """SELECT f.job_id, count(*) n FROM finding f WHERE f.workspace_id = %s AND f.review_status = 'staged'
           AND f.duplicate_of IS NULL GROUP BY f.job_id ORDER BY n DESC""", (ws,)).fetchall()
    if staged:
        n = sum(r["n"] for r in staged)
        return {"stats": f"{n} findings waiting", "insight": f"{n} findings are ready for your review. Accepting one "
                "turns it into a claim with its evidence.", "cta": "Review findings",
                "href": f"#/{ws}/studio/{staged[0]['job_id']}"}
    running = c.execute("SELECT id, title FROM research_job WHERE workspace_id = %s AND kind IN "
                        "('research','maintenance','verification') AND status IN ('queued','running','verifying') "
                        "ORDER BY created_at LIMIT 1", (ws,)).fetchone()
    stats = (f"{w['claims']} claims · {w['skills']} skill{'s' if w['skills'] != 1 else ''}"
             if w["claims"] else "Not started")
    if running:
        return {"stats": stats, "insight": f"Research in progress: {running['title']}", "cta": "Watch it",
                "href": f"#/{ws}/studio/{running['id']}"}
    if not w["claims"]:
        return {"stats": stats, "insight": "Your first question is ready to run whenever you are.",
                "cta": "Start research", "href": f"#/{ws}/studio"}
    gap = c.execute("SELECT id, title, gap_reason FROM topic WHERE workspace_id = %s AND kind = 'gap' "
                    "ORDER BY created_at LIMIT 1", (ws,)).fetchone()
    if gap:
        return {"stats": stats, "insight": f"Gap: {gap['title']}. {gap['gap_reason'] or ''}".strip(),
                "cta": "Research the gap", "href": f"#/{ws}/wiki/{gap['id']}"}
    topic = c.execute("SELECT id, title FROM topic WHERE workspace_id = %s AND kind = 'topic' "
                      "ORDER BY updated_at DESC LIMIT 1", (ws,)).fetchone()
    if topic:
        return {"stats": stats, "insight": f"Latest in your wiki: {topic['title']}.", "cta": "Open the wiki",
                "href": f"#/{ws}/wiki/{topic['id']}"}
    return {"stats": stats, "insight": "Your claims are ready to be organised into a wiki.", "cta": "Open the wiki",
            "href": f"#/{ws}/wiki"}


@app.get("/api/home")
def home(c: psycopg.Connection = Conn):
    wss = list_workspaces(c)
    names = {w["id"]: w["name"] for w in wss}
    priority = {k: n for n, k in enumerate(("findings", "skill_candidate", "evaluation", "impact", "reflection",
                                             "principle_candidate", "reflection_suggested", "maintenance", "consent",
                                             "report", "job_failed"))}
    decisions = sorted(({**i, "workspace_name": names.get(i["workspace_id"])} for i in _open_items(c)),
                       key=lambda i: priority.get(i["kind"], 99))
    skill = c.execute(
        """SELECT s.id, s.name, s.workspace_id, sv.version, r.summary, r.created_at AS evaluated_at
           FROM skill s JOIN skill_version sv ON sv.id = s.active_version_id
           LEFT JOIN LATERAL (SELECT summary, created_at FROM eval_run e WHERE e.subject_id = sv.id
                              AND e.status = 'completed' ORDER BY created_at DESC LIMIT 1) r ON true
           WHERE s.retired_at IS NULL
           ORDER BY s.favorite_at IS NOT NULL DESC, r.created_at DESC NULLS LAST, s.created_at DESC LIMIT 1""").fetchone()
    week = c.execute(
        """SELECT
             (SELECT count(*) FROM research_job WHERE kind IN ('research','maintenance')
                AND created_at > now() - interval '7 days') AS research,
             (SELECT count(*) FROM claim_version WHERE recorded_at > now() - interval '7 days'
                AND status IN ('provisional','reviewed')) AS claims,
             (SELECT count(*) FROM skill WHERE active_version_id IS NOT NULL AND retired_at IS NULL) AS skills_live,
             (SELECT count(*) FROM experience_memory WHERE created_at > now() - interval '7 days'
                AND deleted_at IS NULL) AS memories,
             (SELECT count(*) FROM reflection WHERE created_at > now() - interval '7 days') AS reflections"""
    ).fetchone()
    return {"workspaces": [{**{k: w[k] for k in ("id", "name", "kind", "claims", "skills", "inbox")},
                            **_insight(c, w)} for w in wss],
            "decisions": decisions, "skill": skill, "week": week,
            "published": c.execute(
                """SELECT f.workspace_id, w.name AS workspace_name, cv.claim_id, cv.statement, cv.recorded_at,
                          f.verification->>'verdict' AS verdict
                   FROM finding f JOIN claim_version cv ON cv.id = f.claim_version_id
                   JOIN workspace w ON w.id = f.workspace_id
                   WHERE f.review_status = 'accepted' AND f.review_note LIKE 'published automatically%%'
                     AND cv.recorded_at > now() - interval '7 days'
                   ORDER BY cv.recorded_at DESC LIMIT 8""").fetchall(),
            "held_back": c.execute(
                """SELECT count(*) AS n FROM finding f JOIN research_job j ON j.id = f.job_id
                   WHERE f.review_status = 'rejected' AND f.review_note LIKE 'not published:%%'
                     AND j.created_at > now() - interval '7 days'""").fetchone()["n"],
            "recall": c.execute(
                """SELECT t.workspace_id, w.name AS workspace_name, count(*) AS due FROM recall_item r
                   JOIN topic t ON t.id = r.topic_id JOIN workspace w ON w.id = t.workspace_id
                   WHERE NOT r.retired AND r.due_at <= now() GROUP BY t.workspace_id, w.name
                   ORDER BY count(*) DESC""").fetchall(),
            "today": today_svc.view(c)}


@app.get("/api/today/fact")
def today_fact(offset: int = 0, c: psycopg.Connection = Conn):
    """Another fact of the day: the day's list, stepped through."""
    return today_svc.fact(c, offset=offset)


class SaveFact(BaseModel):
    claim_id: UUID
    topic_id: UUID


@app.post("/api/today/fact/save")
def today_fact_save(body: SaveFact, c: psycopg.Connection = Conn):
    """Save a fact for spaced review: its figure becomes the answer to recall."""
    try:
        return today_svc.save_fact(c, body.claim_id, body.topic_id)
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


# =========================================================================== wiki

@app.get("/api/workspaces/{ws}/wiki")
def wiki_index(ws: str, q: str | None = None, all: bool = False, c: psycopg.Connection = Conn):
    return {**wiki.list_wiki(c, ws, q, everything=all), "auto_wiki": wiki.auto_enabled(c, ws)}


# =========================================================================== encyclopedia

@app.get("/api/encyclopedia")
def encyclopedia_status(c: psycopg.Connection = Conn):
    """Where the encyclopedia stands: pages by status, the rebuild (if any) and its progress."""
    counts = {r["status"]: r["n"] for r in c.execute(
        "SELECT status, count(*) n FROM topic WHERE kind = 'topic' AND type_key IS NOT NULL GROUP BY status")}
    legacy = c.execute("SELECT count(*) n FROM topic WHERE kind = 'topic' AND type_key IS NULL "
                       "AND status = 'live'").fetchone()["n"]
    job = c.execute("""SELECT id, status, status_reason, output, created_at, finished_at, notional_cost_usd
                       FROM research_job WHERE kind = 'wiki_rebuild' ORDER BY created_at DESC LIMIT 1""").fetchone()
    from intelligence.services import encyclopedia as enc
    return {"pages": counts, "old_pages": legacy, "rebuild": job, "types": len(enc.all_types(c))}


@app.post("/api/encyclopedia/rebuild")
def encyclopedia_rebuild(c: psycopg.Connection = Conn):
    from intelligence.jobs import rebuild
    ws = c.execute("SELECT id FROM workspace ORDER BY created_at LIMIT 1").fetchone()["id"]
    return {"job_id": rebuild.start(c, ws)}


@app.get("/api/page-types")
def page_types(c: psycopg.Connection = Conn):
    from intelligence.services import encyclopedia as enc
    return {"types": enc.types_view(c), "blocks": enc.BLOCKS}


class PageTypePatch(BaseModel):
    name: str | None = None
    purpose: str | None = None
    infobox: list[str] | None = None
    sections: list[str] | None = None
    blocks: list[str] | None = None


@app.patch("/api/page-types/{key}")
def patch_page_type(key: str, body: PageTypePatch, c: psycopg.Connection = Conn):
    from intelligence.services import encyclopedia as enc
    enc.update_type(c, key, name=body.name, purpose=body.purpose, infobox=body.infobox, sections=body.sections,
                    blocks=body.blocks)
    return {"ok": True}


class PageTypeMerge(BaseModel):
    into: str


@app.post("/api/page-types/{key}/merge")
def merge_page_type(key: str, body: PageTypeMerge, c: psycopg.Connection = Conn):
    from intelligence.services import encyclopedia as enc
    return {"pages": enc.merge_types(c, key, body.into)}


# =========================================================================== Ask's test sets

@app.get("/api/ask-eval")
def ask_eval_overview(c: psycopg.Connection = Conn):
    items = c.execute("""SELECT id, set_name, kind, question, history, expected, checked, gold_claims, hidden_claims
                         FROM ask_eval_item ORDER BY set_name, created_at""").fetchall()
    statements = {r["claim_id"]: r["statement"] for r in c.execute(
        """SELECT DISTINCT ON (claim_id) claim_id, statement FROM claim_version
           WHERE claim_id = ANY(%s::uuid[]) ORDER BY claim_id, version DESC""",
        ([str(x) for it in items for x in it["gold_claims"] + it["hidden_claims"]],))}
    for it in items:
        it["gold"] = [{"id": x, "statement": statements.get(x, "")} for x in it.pop("gold_claims")]
        it["hidden"] = [{"id": x, "statement": statements.get(x, "")} for x in it.pop("hidden_claims")]
    runs = c.execute("SELECT id, set_name, design, summary, created_at FROM ask_eval_run "
                     "ORDER BY created_at DESC LIMIT 20").fetchall()
    jobs = c.execute("""SELECT id, status, status_reason, input, created_at FROM research_job WHERE kind = 'ask_eval'
                        ORDER BY created_at DESC LIMIT 5""").fetchall()
    return {"retrieval": [i for i in items if i["set_name"] == "retrieval"],
            "answer": [i for i in items if i["set_name"] == "answer"], "runs": runs, "jobs": jobs}


class AskEvalReq(BaseModel):
    action: str
    designs: list[str] | None = None


@app.post("/api/ask-eval")
def ask_eval_start(body: AskEvalReq, c: psycopg.Connection = Conn):
    if body.action not in ("generate", "retrieval", "answers"):
        raise HTTPException(422, "action must be generate, retrieval or answers")
    if body.action == "answers" and any(d not in ("whole", "focused") for d in body.designs or ["focused"]):
        raise HTTPException(422, "designs are whole and focused")
    ws = c.execute("SELECT id FROM workspace ORDER BY created_at LIMIT 1").fetchone()["id"]
    titles = {"generate": "Write Ask's test questions", "retrieval": "Test Ask's search",
              "answers": "Test Ask's answers"}
    return {"job_id": repo.enqueue_job(c, ws, titles[body.action], kind="ask_eval", title=titles[body.action],
                                       input={"action": body.action, "designs": body.designs or ["focused"]})}


class AskEvalItemPatch(BaseModel):
    checked: bool | None = None
    expected: str | None = None
    question: str | None = None


@app.patch("/api/ask-eval/{iid}")
def ask_eval_item(iid: UUID, body: AskEvalItemPatch, c: psycopg.Connection = Conn):
    must(c.execute("""UPDATE ask_eval_item SET checked = coalesce(%s, checked), expected = coalesce(%s, expected),
                      question = coalesce(%s, question) WHERE id = %s RETURNING id""",
                   (body.checked, body.expected, body.question, iid)).fetchone(), "item not found")
    return {"ok": True}


@app.delete("/api/ask-eval/{iid}")
def ask_eval_delete(iid: UUID, c: psycopg.Connection = Conn):
    c.execute("DELETE FROM ask_eval_item WHERE id = %s", (iid,))
    return {"ok": True}


@app.post("/api/workspaces/{ws}/wiki/organize")
def wiki_organize(ws: str, c: psycopg.Connection = Conn):
    must(c.execute("SELECT 1 FROM workspace WHERE id = %s", (ws,)).fetchone(), "workspace not found")
    return {"job_id": wiki.schedule_organize(c, ws, reason="requested", actor="owner", delay=None)}


class TopicIn(BaseModel):
    title: str
    summary: str = ""
    parent_id: UUID | None = None
    type_key: str | None = None


@app.post("/api/workspaces/{ws}/topics")
def create_topic(ws: str, body: TopicIn, c: psycopg.Connection = Conn):
    return {"id": wiki.create_topic(c, ws, body.title, body.summary, parent_id=body.parent_id, type_key=body.type_key)}


@app.get("/api/topics/{tid}")
def get_topic(tid: UUID, c: psycopg.Connection = Conn):
    return must(wiki.get_topic(c, tid), "topic not found")


class TopicPatch(BaseModel):
    title: str | None = None
    summary: str | None = None
    parent_id: UUID | None = None
    clear_parent: bool = False
    type_key: str | None = None
    categories: list[str] | None = None


@app.patch("/api/topics/{tid}")
def patch_topic(tid: UUID, body: TopicPatch, c: psycopg.Connection = Conn):
    wiki.update_topic(c, tid, title=body.title, summary=body.summary,
                      parent_id=None if body.clear_parent else (body.parent_id or "keep"), type_key=body.type_key,
                      categories=body.categories)
    return {"ok": True}


@app.delete("/api/topics/{tid}")
def delete_topic(tid: UUID, c: psycopg.Connection = Conn):
    wiki.delete_topic(c, tid)
    return {"ok": True}


class ClaimAssign(BaseModel):
    claim_id: UUID
    remove: bool = False


@app.post("/api/topics/{tid}/claims")
def assign_claim(tid: UUID, body: ClaimAssign, c: psycopg.Connection = Conn):
    wiki.assign_claim(c, tid, body.claim_id, remove=body.remove)
    return {"ok": True}


def _topic_ws(c: psycopg.Connection, tid: UUID) -> str:
    return must(c.execute("SELECT workspace_id FROM topic WHERE id = %s", (tid,)).fetchone(),
                "topic not found")["workspace_id"]


@app.post("/api/topics/{tid}/article")
def write_article(tid: UUID, c: psycopg.Connection = Conn):
    return {"job_id": wiki.enqueue_article(c, _topic_ws(c, tid), tid)}


@app.post("/api/topics/{tid}/skill")
def write_skill_from_topic(tid: UUID, c: psycopg.Connection = Conn):
    """Have a skill written from this page now. Its test decides whether it is used."""
    return {"job_id": library.write_from_topic(c, tid)}


class LearnedReq(BaseModel):
    learned: bool = True


@app.post("/api/topics/{tid}/learned")
def mark_learned(tid: UUID, body: LearnedReq, c: psycopg.Connection = Conn):
    _topic_ws(c, tid)
    return lessons.set_learned(c, tid, body.learned)


class RecallRating(BaseModel):
    result: str
    index: int | None = None


def _result(r: RecallRating) -> str:
    if r.result not in ("got", "not"):
        raise HTTPException(422, "result must be got or not")
    return r.result


@app.post("/api/topics/{tid}/recall")
def rate_lesson_question(tid: UUID, body: RecallRating, c: psycopg.Connection = Conn):
    _topic_ws(c, tid)
    return must(lessons.rate_question(c, tid, body.index or 0, _result(body)), "question not found")


@app.get("/api/workspaces/{ws}/recall")
def recall_due(ws: str, c: psycopg.Connection = Conn):
    must(repo.get_workspace(c, ws))
    return lessons.due(c, ws)


@app.post("/api/recall/{iid}")
def rate_recall(iid: UUID, body: RecallRating, c: psycopg.Connection = Conn):
    return must(lessons.rate(c, iid, _result(body)), "item not found")


class TopicResearch(BaseModel):
    question: str = Field(min_length=3, max_length=1000)


@app.post("/api/topics/{tid}/research")
def research_question(tid: UUID, body: TopicResearch, c: psycopg.Connection = Conn):
    """Research an open question of a lesson. Accepted findings grow the topic's claims."""
    ws = _topic_ws(c, tid)
    t = c.execute("SELECT title FROM topic WHERE id = %s", (tid,)).fetchone()
    jid = repo.enqueue_job(c, ws, f"{body.question}\n\nContext: the wiki topic “{t['title']}”.", mode="auto",
                           title=body.question[:120], input={"topic_id": str(tid), "question": body.question})
    return {"id": jid}


class BannerReq(BaseModel):
    style_key: str | None = None


@app.post("/api/topics/{tid}/banner")
def new_banner(tid: UUID, body: BannerReq, c: psycopg.Connection = Conn):
    return {"job_id": wiki.enqueue_banner(c, _topic_ws(c, tid), tid, style_key=body.style_key)}


class BannerLock(BaseModel):
    locked: bool = True


@app.post("/api/topics/{tid}/banner/lock")
def lock_banner(tid: UUID, body: BannerLock, c: psycopg.Connection = Conn):
    banners.set_lock(c, tid, body.locked)
    return {"ok": True}


class BannerSelect(BaseModel):
    banner_id: UUID


@app.post("/api/topics/{tid}/banner/select")
def select_banner(tid: UUID, body: BannerSelect, c: psycopg.Connection = Conn):
    banners.select(c, tid, body.banner_id)
    return {"ok": True}


@app.get("/api/banners/{bid}.svg")
def banner_svg(bid: UUID, c: psycopg.Connection = Conn):
    """The UI's banner address. A painted (raster) banner redirects to its WebP at /api/banners/{bid}."""
    row = must(c.execute("SELECT svg FROM topic_banner WHERE id = %s", (bid,)).fetchone())
    if row["svg"] is None:
        return RedirectResponse(f"/api/banners/{bid}", status_code=307)
    return Response(row["svg"], media_type="image/svg+xml", headers={
        "Cache-Control": "public, max-age=31536000, immutable",
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'",
        "X-Content-Type-Options": "nosniff"})


@app.get("/api/banners/{bid}")
def banner_art(bid: UUID, c: psycopg.Connection = Conn):
    """A banner in whatever form it was made: sanitised SVG or re-encoded WebP."""
    row = must(c.execute("SELECT svg, image, image_type FROM topic_banner WHERE id = %s", (bid,)).fetchone())
    body, media = (row["svg"], "image/svg+xml") if row["svg"] is not None else (bytes(row["image"]), row["image_type"])
    return Response(body, media_type=media, headers={
        "Cache-Control": "public, max-age=31536000, immutable",
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'",
        "X-Content-Type-Options": "nosniff"})


@app.get("/api/fact-art/{aid}")
def fact_art(aid: UUID, c: psycopg.Connection = Conn):
    """A fact of the day's own drawing: sanitised SVG or re-encoded WebP."""
    row = must(c.execute("SELECT svg, image, image_type FROM fact_art WHERE id = %s", (aid,)).fetchone())
    body, media = (row["svg"], "image/svg+xml") if row["svg"] is not None else (bytes(row["image"]), row["image_type"])
    return Response(body, media_type=media, headers={
        "Cache-Control": "public, max-age=31536000, immutable",
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'",
        "X-Content-Type-Options": "nosniff"})


@app.get("/api/banner-styles")
def list_banner_styles():
    return [s.public() for s in banner_styles.STYLES]


@app.get("/api/banner-styles/{key}/swatch")
def banner_style_swatch(key: str):
    """The style's sample for the picker: an owl drawn in that style (sanitised SVG or re-encoded WebP)."""
    f = banner_styles.swatch_file(key) if key in banner_styles.BY_KEY else None
    if f is None:
        raise HTTPException(404, "no swatch for this style")
    return Response(f.read_bytes(), media_type="image/svg+xml" if f.suffix == ".svg" else "image/webp", headers={
        "Cache-Control": "public, max-age=31536000, immutable",
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'",
        "X-Content-Type-Options": "nosniff"})


@app.get("/api/workspaces/{ws}/graph")
def get_graph(ws: str, c: psycopg.Connection = Conn):
    return graph.workspace_graph(c, ws)


@app.get("/api/workspaces/{ws}/search")
def search(ws: str, q: str, c: psycopg.Connection = Conn):
    return graph.search(c, ws, q)


@app.get("/api/status")
def status(c: psycopg.Connection = Conn):
    mon = RateLimitMonitor(repo.PgRateLimitStore(c))
    mon.refresh()
    return {
        "rate_limits": mon.summary()["snapshots"],
        "blocked_until": mon.blocked_until(),
        "queue": c.execute("SELECT status, count(*) n FROM research_job GROUP BY status").fetchall(),
        "running": c.execute("SELECT id, workspace_id, kind, title, status, started_at, notional_cost_usd FROM "
                             "research_job WHERE status IN ('running','cancel_requested','paused','queued') "
                             "ORDER BY created_at").fetchall(),
        "workers": c.execute("SELECT *, seen_at > now() - interval '60 seconds' AS alive FROM worker_heartbeat "
                             "ORDER BY seen_at DESC LIMIT 10").fetchall(),
        "cost_7d": c.execute("SELECT coalesce(sum(notional_cost_usd), 0) AS usd FROM research_job "
                             "WHERE created_at > now() - interval '7 days'").fetchone()["usd"],
        "recent_limits": c.execute("SELECT * FROM rate_limit_snapshot ORDER BY observed_at DESC LIMIT 20").fetchall(),
        "api": {**anthropic_api.status(c), "efforts": list(ask_api.EFFORTS),
                "default_effort": ask_api.default_effort()},
    }


DEFAULT_JOB_SECONDS = 60


@app.get("/api/worker")
def worker_now(c: psycopg.Connection = Conn):
    """What the worker is doing right now, what it will take next (in claim order) and what it just finished."""
    mon = RateLimitMonitor(repo.PgRateLimitStore(c))
    mon.refresh()
    cols = ("j.id, j.workspace_id, w.name AS workspace_name, j.kind, j.mode, j.title, j.status, j.status_reason, "
            "j.attempts, j.max_attempts, j.locked_by, j.created_at, j.started_at, j.finished_at, j.run_after, "
            "j.heartbeat_at, j.notional_cost_usd")
    avg = {r["kind"]: float(r["s"]) for r in c.execute(
        """SELECT kind, percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM finished_at - started_at)) AS s
           FROM research_job WHERE finished_at > now() - interval '14 days' AND started_at IS NOT NULL
             AND status IN ('completed', 'published', 'review_ready', 'verifying') GROUP BY kind""")}
    current = c.execute(f"""SELECT {cols}, extract(epoch FROM now() - j.started_at) AS elapsed_s,
                                   (SELECT max(seq) FROM job_event e WHERE e.job_id = j.id) AS last_seq
                            FROM research_job j JOIN workspace w ON w.id = j.workspace_id
                            WHERE j.status IN ('running', 'cancel_requested') ORDER BY j.started_at""").fetchall()
    queued = c.execute(f"""SELECT {cols} FROM research_job j JOIN workspace w ON w.id = j.workspace_id
                           WHERE j.status = 'queued' ORDER BY j.run_after, j.created_at""").fetchall()
    workers = c.execute("SELECT worker_id, seen_at FROM worker_heartbeat "
                        "WHERE seen_at > now() - interval '60 seconds' ORDER BY worker_id").fetchall()
    # Estimated start times, assuming the workers take the queue in order, one job each at a time.
    free_in = sorted(max(5.0, avg.get(j["kind"], DEFAULT_JOB_SECONDS) - float(j["elapsed_s"] or 0)) for j in current)
    slots = (free_in + [0.0] * max(0, len(workers) - len(free_in)))[:max(1, len(workers))] or [0.0]
    now = datetime.now(UTC)
    for j in queued:
        waits = max(0.0, (j["run_after"] - now).total_seconds())
        i = min(range(len(slots)), key=lambda k: slots[k])
        start = max(slots[i], waits)
        j["eta_s"] = round(start)
        j["typical_s"] = round(avg.get(j["kind"], DEFAULT_JOB_SECONDS))
        slots[i] = start + avg.get(j["kind"], DEFAULT_JOB_SECONDS)
    for j in current:
        j["typical_s"] = round(avg.get(j["kind"], DEFAULT_JOB_SECONDS))
    recent = c.execute(f"""SELECT {cols}, extract(epoch FROM j.finished_at - j.started_at) AS took_s
                           FROM research_job j JOIN workspace w ON w.id = j.workspace_id
                           WHERE j.finished_at IS NOT NULL ORDER BY j.finished_at DESC LIMIT 12""").fetchall()
    return {"workers": workers, "blocked_until": mon.blocked_until(), "current": current,
            "queue": [j for j in queued if j["run_after"] <= now],
            "scheduled": [j for j in queued if j["run_after"] > now], "recent": recent}


@app.get("/api/workspaces/{ws}/watches")
def watches(ws: str, c: psycopg.Connection = Conn):
    return c.execute("SELECT * FROM domain_watch WHERE workspace_id = %s ORDER BY created_at", (ws,)).fetchall()


class WatchIn(BaseModel):
    query: str
    cadence_days: int = 14
    enabled: bool = False


@app.post("/api/workspaces/{ws}/watches")
def add_watch(ws: str, body: WatchIn, c: psycopg.Connection = Conn):
    wid = c.execute("INSERT INTO domain_watch (workspace_id, query, cadence_days, enabled) VALUES (%s,%s,%s,%s) "
                    "RETURNING id", (ws, body.query, body.cadence_days, body.enabled)).fetchone()["id"]
    repo.audit(c, "owner", "watch.created", "domain_watch", wid, enabled=body.enabled)
    return {"id": wid}


class WatchPatch(BaseModel):
    query: str | None = None
    cadence_days: int | None = None
    enabled: bool | None = None


@app.patch("/api/watches/{wid}")
def patch_watch(wid: UUID, body: WatchPatch, c: psycopg.Connection = Conn):
    for k, v in body.model_dump(exclude_none=True).items():
        c.execute(f"UPDATE domain_watch SET {k} = %s WHERE id = %s", (v, wid))
    repo.audit(c, "owner", "watch.changed", "domain_watch", wid, **body.model_dump(exclude_none=True))
    return must(c.execute("SELECT * FROM domain_watch WHERE id = %s", (wid,)).fetchone())


@app.delete("/api/watches/{wid}")
def delete_watch(wid: UUID, c: psycopg.Connection = Conn):
    c.execute("DELETE FROM domain_watch WHERE id = %s", (wid,))
    return {"ok": True}


@app.get("/api/audit")
def audit_log(object_id: str | None = None, c: psycopg.Connection = Conn):
    return c.execute("SELECT * FROM audit_event WHERE %s::text IS NULL OR object_id = %s ORDER BY at DESC LIMIT 200",
                     (object_id, object_id)).fetchall()


# =========================================================================== frontend

if WEB_DIST.exists():
    class HashedAssets(StaticFiles):
        """Vite puts a content hash in every asset name, so browsers may keep them for a year."""

        def file_response(self, *args, **kwargs):
            r = super().file_response(*args, **kwargs)
            r.headers["Cache-Control"] = "public, max-age=31536000, immutable"
            return r

    app.mount("/assets", HashedAssets(directory=WEB_DIST / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        f = WEB_DIST / path
        if path and f.is_file() and WEB_DIST in f.resolve().parents:
            return FileResponse(f)
        if path.startswith("api/"):
            raise HTTPException(404, "no such endpoint")
        # The app routes by hash; any other path is a real 404, rendered by the app's own not-found view. index.html
        # names the current build's assets, so the browser asks for it afresh each time: a kept copy would keep
        # running the old app (its assets are cached for a year) after an update.
        return FileResponse(WEB_DIST / "index.html", status_code=200 if path in ("", "index.html") else 404,
                            headers={"Cache-Control": "no-cache"})
