"""Durable job worker: claims jobs from Postgres and dispatches them by kind.

Rate limits (RateLimitEvent -> RateLimitMonitor, state shared in Postgres):
* before claiming: if a limit is active the worker sleeps instead of claiming;
* refused at preflight or halted mid-run: the job is 'paused' with run_after =
  the limit's reset time and re-queued automatically afterwards (a pause does
  not count as a failed attempt);
* no silent overage: continuing into paid usage halts the job.

Domain maintenance: enabled domain watches (disabled by default) enqueue a
maintenance research job when due, never while a rate limit is active.

Skills by themselves: once a minute, while nothing waits or runs, one wiki page with
enough claims and no skill gets a skill written from it (a few a day; see
services/library.py). A job of yours waits at most for the one step that is running.
"""

from __future__ import annotations

import os
import socket
import time
import traceback
from datetime import UTC, datetime
from importlib.metadata import version
from typing import Any

import anyio
import psycopg

from intelligence import db
from intelligence.db import repo
from intelligence.jobs import HANDLERS, Interrupted, JobContext
from intelligence.runtime import RateLimitMonitor
from intelligence.services import inbox, library

HEARTBEAT_S = 10
SCOUT_EVERY_S = 60
RECOVER_EVERY_S = 60  # jobs whose worker died without saying so (killed, crashed) go back in the queue


def worker_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}"


def requeue_paused(conn: psycopg.Connection) -> int:
    return conn.execute(
        "UPDATE research_job SET status = 'queued' WHERE status = 'paused' AND run_after <= now()"
    ).rowcount


def schedule_watches(conn: psycopg.Connection) -> int:
    due = conn.execute(
        """SELECT w.* FROM domain_watch w WHERE w.enabled
             AND (w.last_run_at IS NULL OR w.last_run_at + make_interval(days => w.cadence_days) <= now())
             AND NOT EXISTS (SELECT 1 FROM research_job j WHERE j.id = w.last_job_id
                             AND j.status IN ('queued','running','paused','verifying'))""").fetchall()
    for w in due:
        jid = repo.enqueue_job(
            conn, w["workspace_id"],
            f"Domain maintenance: look for new, changed or retracted evidence about: {w['query']}. Compare with "
            "the approved knowledge (search_knowledge first) and stage only findings that are new or that "
            "contradict an existing claim; state each as what the evidence now shows, so its sources support "
            "it. Say explicitly when nothing has changed.",
            mode="quick", kind="maintenance", title=f"Maintenance: {w['query'][:120]}",
            input={"watch_id": str(w["id"])}, actor="scheduler")
        conn.execute("UPDATE domain_watch SET last_run_at = now(), last_job_id = %s WHERE id = %s", (jid, w["id"]))
    return len(due)


def beat(conn: psycopg.Connection, wid: str) -> None:
    conn.execute("""INSERT INTO worker_heartbeat (worker_id, seen_at) VALUES (%s, now())
                    ON CONFLICT (worker_id) DO UPDATE SET seen_at = now()""", (wid,))


async def process_job(conn: psycopg.Connection, job: dict[str, Any], monitor: RateLimitMonitor,
                      wid: str | None = None) -> str:
    job_id = job["id"]
    workspace = repo.get_workspace(conn, job["workspace_id"])
    repo.update_job(conn, job_id, sdk_version=version("claude-agent-sdk"))
    ctx = JobContext(conn, job, workspace, monitor,
                     cost=float(job.get("notional_cost_usd") or 0))
    handler = HANDLERS[job["kind"]]

    async def heartbeat_loop() -> None:
        while True:
            await anyio.sleep(HEARTBEAT_S)
            if wid:
                beat(conn, wid)
            if repo.heartbeat(conn, job_id) == "cancel_requested":
                ctx.cancel.set()

    status, reason, run_after = "failed", None, None

    async def run_handler() -> None:
        # Exceptions are handled here, inside the task group, so they are not wrapped in an ExceptionGroup.
        nonlocal status, reason, run_after
        try:
            status, reason = await handler(ctx)
        except Interrupted as e:
            status, reason, run_after = e.status, e.reason, e.run_after
        except Exception as e:  # noqa: BLE001 - a handler bug must not kill the worker
            status, reason = "failed", f"{type(e).__name__}: {e}"
            traceback.print_exc()

    async with anyio.create_task_group() as tg:
        tg.start_soon(heartbeat_loop)
        try:
            await run_handler()
        finally:
            tg.cancel_scope.cancel()

    fields: dict[str, Any] = {"status": status, "status_reason": reason, "locked_by": None}
    if status == "paused":
        conn.execute("UPDATE research_job SET attempts = greatest(attempts - 1, 0) WHERE id = %s", (job_id,))
        fields["run_after"] = run_after
    elif status == "queued":
        fields["run_after"] = run_after
    elif status != "verifying":
        fields["finished_at"] = datetime.now(UTC)
    repo.update_job(conn, job_id, **fields)
    if status == "failed":
        inbox.add(conn, job["workspace_id"], "job_failed", "research_job", job_id,
                  f"{job['kind']} failed: {job['title'][:100]}", reason=reason)
    repo.audit(conn, "worker", f"job.{status}", "research_job", job_id, kind=job["kind"], reason=reason,
               cost=round(ctx.cost, 4))
    return status


def on_stop(wid: str, conninfo: str | None) -> None:
    """On SIGTERM or Ctrl-C (a restart), hand this worker's job back to the queue before exiting, so it neither
    sits as "running" for nobody nor waits for the stale-job check."""
    import signal

    def handler(signum, _frame):
        try:
            with db.connect(conninfo) as c:  # its own connection: the worker's may be mid-query
                if n := repo.release_worker_jobs(c, wid):
                    print(f"[{wid}] stopping: {n} job(s) back in the queue", flush=True)
        finally:
            os._exit(128 + signum)

    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, handler)


async def run_worker(*, once: bool = False, poll_s: float = 5.0, conninfo: str | None = None) -> None:
    conn = db.connect(conninfo)
    monitor = RateLimitMonitor(repo.PgRateLimitStore(conn))
    wid = worker_id()
    last_scout = 0.0
    on_stop(wid, conninfo)
    last_recover = 0.0
    while True:
        if time.time() - last_recover >= RECOVER_EVERY_S:
            last_recover = time.time()
            if recovered := repo.recover_stale_jobs(conn):
                print(f"recovered {recovered} stale job(s)", flush=True)
        beat(conn, wid)
        requeue_paused(conn)
        monitor.refresh()
        until = monitor.blocked_until()
        if until:
            print(f"rate limit active until {time.ctime(until)}; not claiming jobs")
            if once:
                return
            await anyio.sleep(min(60, max(5, until - time.time())))
            continue
        schedule_watches(conn)
        if time.time() - last_scout >= SCOUT_EVERY_S:  # a skill from a wiki page, only while the queue is idle
            last_scout = time.time()
            if jid := library.schedule_skills(conn):
                print(f"[{wid}] writing a skill from a wiki page: job {jid}", flush=True)
        job = repo.claim_next_job(conn, wid)
        if job is None:
            if once:
                return
            await anyio.sleep(poll_s)
            continue
        print(f"[{wid}] running {job['kind']} {job['id']} in {job['workspace_id']}: {job['title']}", flush=True)
        status = await process_job(conn, job, monitor, wid)
        print(f"[{wid}] {job['id']} -> {status}", flush=True)
        if once:
            return
