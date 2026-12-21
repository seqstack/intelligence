"""Command line: python -m intelligence <command>

  migrate                       apply database migrations
  seed                          create the initial workspaces (idempotent)
  workspaces                    list workspaces
  enqueue WS [PROMPT] [--mode]  queue a research job (PROMPT defaults to the workspace's initial prompt)
  worker [--once]               run the job worker
  jobs [--workspace WS]         list recent jobs
  show JOB                      job details, workers, findings and report
  cancel JOB                    request cancellation
  ratelimits                    latest subscription rate-limit state
  serve [--port 8770]           run the web app (API + UI) on 127.0.0.1
  up [--port 8770]              migrate, then run the web app and one worker together
  fixtures                      load the synthetic evaluation case library (idempotent)
  index [--search Q]            bring the Ask search index up to date (local embeddings); optionally try a query
  banner-gallery TOPIC OUT      draw TOPIC (id or title) in every banner style into folder OUT, for comparison;
                                [--styles k1,k2] [--redo k1,k2] [--concurrency 3]; stores nothing in the database
  banner-swatches               draw the style picker's samples (an owl in every style) into the package;
                                [--styles k1,k2] [--redo k1,k2] [--concurrency 3]; existing ones are kept
"""

from __future__ import annotations

import argparse
import json
import sys

import anyio

from intelligence import db
from intelligence.db import repo


def _migrate(conn):
    """Migrations, then the one-off folding of separate subjects into one encyclopedia (a no-op once done)."""
    from intelligence.services import subjects

    applied = db.migrate(conn)
    unified = subjects.unify(conn)
    if unified:
        print(f"merged {len(unified['merged'])} subjects into one encyclopedia")
    from intelligence.jobs import relabel
    if relabel.enqueue_once(conn):
        print("queued a check of source labels on claims with no backing source")
    return applied


def cmd_migrate(conn, _a):
    applied = _migrate(conn)
    print("applied:", applied or "nothing (up to date)")


def cmd_seed(conn, _a):
    from intelligence.seed import run_seed

    for r in run_seed(conn):
        print(f"{r['workspace']}: {'created' if r['created'] else 'exists, unchanged'}"
              f"; historical context added: {r['contexts_added']} (consent pending)")


def cmd_workspaces(conn, _a):
    for w in conn.execute("SELECT id, name, kind FROM workspace ORDER BY (config->>'rollout_order')::int"):
        print(f"{w['id']:30} {w['kind']:11} {w['name']}")


def cmd_enqueue(conn, a):
    ws = repo.get_workspace(conn, a.workspace)
    if ws is None:
        sys.exit(f"unknown workspace {a.workspace}")
    prompt = a.prompt or ws["config"]["initial_prompt"]
    mode = a.mode or "auto"
    job_id = repo.enqueue_job(conn, a.workspace, prompt, mode=mode, title=a.title)
    print(f"queued {job_id} ({mode})")


def cmd_worker(_conn, a):
    from intelligence.worker import run_worker

    anyio.run(lambda: run_worker(once=a.once))


def cmd_serve(_conn, a):
    import uvicorn

    from intelligence import api

    class Server(uvicorn.Server):
        def handle_exit(self, sig, frame):
            api.STOPPING.set()  # open live streams end themselves rather than being cancelled
            super().handle_exit(sig, frame)

    server = Server(uvicorn.Config("intelligence.api:app", host=a.host, port=a.port, log_level="info",
                                   timeout_graceful_shutdown=3))  # a stuck stream must still not block a restart
    try:
        server.run()
    except KeyboardInterrupt:  # Ctrl-C after a clean shutdown, as uvicorn.run treats it
        pass


def cmd_up(conn, a):
    """Web app and worker together (the worker runs as a child process)."""
    import signal
    import subprocess

    _migrate(conn)
    proc = subprocess.Popen([sys.executable, "-m", "intelligence", "worker"])

    def stop_worker(*_):
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=30)

    def on_signal(signum, _frame):
        # uvicorn restores this handler after its graceful shutdown and re-raises the signal.
        stop_worker()
        sys.exit(128 + signum)

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    try:
        cmd_serve(conn, a)
    finally:
        stop_worker()


def cmd_fixtures(conn, _a):
    from intelligence.seed.fixtures import load_fixtures

    print(load_fixtures(conn))


def cmd_jobs(conn, a):
    rows = conn.execute(
        """SELECT j.id, j.workspace_id, coalesce(j.mode, j.kind) AS mode, j.status, j.status_reason, j.notional_cost_usd, j.created_at,
                  (SELECT count(*) FROM finding f WHERE f.job_id = j.id) AS findings
           FROM research_job j WHERE %(ws)s::text IS NULL OR j.workspace_id = %(ws)s
           ORDER BY j.created_at DESC LIMIT 20""",
        {"ws": a.workspace},
    )
    for r in rows:
        cost = f"${r['notional_cost_usd']:.2f}" if r["notional_cost_usd"] is not None else "-"
        print(f"{r['id']}  {r['workspace_id']:28} {r['mode']:12} {r['status']:13} findings={r['findings']:<3}"
              f" {cost:>7}  {r['status_reason'] or ''}")


def cmd_show(conn, a):
    j = repo.get_job(conn, a.job)
    if j is None:
        sys.exit("no such job")
    print(json.dumps({k: j[k] for k in ("id", "workspace_id", "mode", "status", "status_reason", "model",
                                         "cli_version", "session_id", "attempts", "notional_cost_usd",
                                         "started_at", "finished_at")}, default=str, indent=2))
    print("\nworkers:")
    for t in conn.execute("SELECT subagent_type, description, status, usage FROM agent_task WHERE job_id=%s",
                          (j["id"],)):
        print(f"  - {t['subagent_type']}: {t['description']} [{t['status']}] {t['usage'] or ''}")
    print("\nevents:", {r["type"]: r["n"] for r in conn.execute(
        "SELECT type, count(*) n FROM job_event WHERE job_id=%s GROUP BY type ORDER BY 2 DESC", (j["id"],))})
    print("\nfindings:")
    for f in conn.execute(
        """SELECT b.task_id, f.statement, f.verification_status, f.confidence,
                  array_agg(DISTINCT s.domain) AS domains
           FROM finding f JOIN finding_bundle b ON b.id = f.bundle_id
           LEFT JOIN finding_evidence e ON e.finding_id = f.id LEFT JOIN source s ON s.id = e.source_id
           WHERE f.job_id = %s GROUP BY b.task_id, f.id ORDER BY b.task_id, f.ordinal""", (j["id"],)):
        print(f"  [{f['task_id']}] ({f['verification_status']}, {f['confidence']}) {f['statement'][:160]}"
              f"  <{', '.join(d for d in f['domains'] if d)}>")
    rep = conn.execute("SELECT body_md FROM report WHERE job_id=%s ORDER BY created_at DESC LIMIT 1",
                       (j["id"],)).fetchone()
    if rep:
        print("\nreport:\n" + rep["body_md"])


def cmd_cancel(conn, a):
    print(repo.request_cancel(conn, a.job))


def cmd_ratelimits(conn, _a):
    store = repo.PgRateLimitStore(conn)
    for k, s in store.load().items():
        print(k, s)


def cmd_index(conn, a):
    from intelligence.services import search
    print(json.dumps(search.refresh(conn)))
    if a.search:
        from intelligence.jobs.ask_api import Knowledge
        k = Knowledge(conn)
        r = search.rank(conn, a.search)
        print("pages:")
        for pid, score in r["pages"][:8]:
            if pid in k.by_id:
                print(f"  {score:.4f}  {k.names.get(k.by_id[pid]['workspace_id'])} › {k.by_id[pid]['title']}")
        print("claims:")
        for cid, score in r["claims"][:10]:
            if cid in k.claims:
                print(f"  {score:.4f}  {' '.join(k.claims[cid]['statement'].split())[:150]}")


def cmd_banner_gallery(conn, a):
    from pathlib import Path

    from intelligence import gallery
    keys = [k.strip() for k in (a.styles or "").split(",") if k.strip()] or None
    redo = [k.strip() for k in (a.redo or "").split(",") if k.strip()]
    path = anyio.run(gallery.run, conn, a.topic, Path(a.out).expanduser(), keys, a.concurrency, redo)
    print(f"manifest: {path}")


def cmd_banner_swatches(conn, a):
    from intelligence import gallery
    keys = [k.strip() for k in (a.styles or "").split(",") if k.strip()] or None
    redo = [k.strip() for k in (a.redo or "").split(",") if k.strip()]
    print(f"manifest: {anyio.run(gallery.swatches, conn, keys, a.concurrency, redo)}")


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="intelligence")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("migrate")
    sub.add_parser("seed")
    sub.add_parser("workspaces")
    e = sub.add_parser("enqueue")
    e.add_argument("workspace")
    e.add_argument("prompt", nargs="?")
    e.add_argument("--mode", choices=["auto", "quick", "research", "evidence_review"])
    e.add_argument("--title")
    w = sub.add_parser("worker")
    w.add_argument("--once", action="store_true")
    j = sub.add_parser("jobs")
    j.add_argument("--workspace")
    for name in ("show", "cancel"):
        sub.add_parser(name).add_argument("job")
    sub.add_parser("ratelimits")
    sub.add_parser("fixtures")
    sub.add_parser("index").add_argument("--search")
    g = sub.add_parser("banner-gallery")
    g.add_argument("topic")
    g.add_argument("out")
    g.add_argument("--styles")
    g.add_argument("--redo")
    g.add_argument("--concurrency", type=int, default=3)
    sw = sub.add_parser("banner-swatches")
    sw.add_argument("--styles")
    sw.add_argument("--redo")
    sw.add_argument("--concurrency", type=int, default=3)
    for name in ("serve", "up"):
        sp = sub.add_parser(name)
        sp.add_argument("--port", type=int, default=8770)
        sp.add_argument("--host", default="127.0.0.1")
    a = p.parse_args(argv)
    conn = db.connect()
    globals()[f"cmd_{a.cmd.replace('-', '_')}"](conn, a)


if __name__ == "__main__":
    main()
