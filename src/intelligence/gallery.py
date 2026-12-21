"""Banner gallery: draw one topic in every banner style, into a folder, to compare styles.
Also makes the style picker's swatches: an owl drawn small in every style.

Runs the same drawing code as the topic_banner job (``draw_banner``) but stores
nothing in the database: the topic's own banners and history stay untouched.
Files are written as NN-key.svg / NN-key.webp with a manifest.json; styles already
in the manifest are skipped, so an interrupted run resumes where it stopped. Styles
named in ``redo`` are drawn again; their previous files move to earlier/.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import anyio
import psycopg

from intelligence.db import repo
from intelligence.jobs import Interrupted
from intelligence.jobs import wiki as wj
from intelligence.jobs.context import WORKSPACE_ROOT
from intelligence.runtime import RateLimitMonitor
from intelligence.runtime.claude_runtime import run_job
from intelligence.services import banner_styles


def find_topic(conn: psycopg.Connection, ref: str) -> dict[str, Any]:
    rows = conn.execute("SELECT * FROM topic WHERE id::text = %s OR lower(title) = lower(%s)", (ref, ref)).fetchall()
    if len(rows) != 1:
        raise SystemExit(f"{len(rows)} topics match {ref!r}; give the topic id")
    return rows[0]


async def run(conn: psycopg.Connection, topic_ref: str, out: Path, keys: list[str] | None = None,
              concurrency: int = 3, redo: list[str] | None = None) -> Path:
    t = find_topic(conn, topic_ref)
    about = {"id": str(t["id"]), "title": t["title"], "workspace": t["workspace_id"]}
    return await draw_all(conn, wj.subject_for(conn, t), about, out, wj.BANNER, keys, concurrency, redo)


async def swatches(conn: psycopg.Connection, keys: list[str] | None = None, concurrency: int = 3,
                   redo: list[str] | None = None) -> Path:
    """The style picker's samples: an owl in every style, saved as static/swatches/<key>.svg|webp."""
    return await draw_all(conn, wj.OWL, {"title": "Owl"}, banner_styles.SWATCH_DIR, wj.SWATCH, keys, concurrency,
                          redo, numbered=False)


async def draw_all(conn: psycopg.Connection, subject: dict[str, str], about: dict[str, Any], out: Path,
                   canvas: wj.Canvas, keys: list[str] | None = None, concurrency: int = 3,
                   redo: list[str] | None = None, numbered: bool = True) -> Path:
    styles = [s for s in banner_styles.STYLES if not keys or s.key in keys]
    out.mkdir(parents=True, exist_ok=True)
    mpath = out / "manifest.json"
    manifest: dict[str, Any] = json.loads(mpath.read_text()) if mpath.exists() else {}
    manifest |= {"topic": about, "size": [canvas.width, canvas.height]}
    done: dict[str, Any] = {e["key"]: e for e in manifest.get("styles", []) if e.get("file")}
    monitor = RateLimitMonitor(repo.PgRateLimitStore(conn))
    limit = anyio.Semaphore(concurrency)

    def save() -> None:
        order = {s.key: i for i, s in enumerate(banner_styles.STYLES)}
        manifest["styles"] = sorted(done.values(), key=lambda e: order[e["key"]])
        mpath.write_text(json.dumps(manifest, indent=2, ensure_ascii=False))

    async def session(prompt: str, profile: Any) -> Any:
        return await run_job(prompt, profile, workspace_root=WORKSPACE_ROOT, monitor=monitor,
                             job_id=f"gallery-{int(time.time() * 1000) % 10**9}")

    def ensure(o: Any) -> None:
        if o.refused or o.halted_reason:
            raise Interrupted("paused", o.refused or f"rate limit: {o.halted_reason}")
        if o.result is None or o.result.is_error:
            raise Interrupted("failed", "timeout" if o.timed_out else "the session ended without a result")

    async def one(i: int, s: banner_styles.Style) -> None:
        async with limit:
            t0 = time.time()
            entry: dict[str, Any] = {"key": s.key, "name": s.name, "era": s.era, "renderer": s.renderer}
            try:
                d = await wj.draw_banner(session, ensure, s, subject, canvas)
            except Interrupted as e:
                entry["error"] = e.reason
                print(f"  ✗ {s.key}: {entry['error']}", flush=True)
            else:
                name = f"{f'{i + 1:02d}-' if numbered else ''}{s.key}.{'svg' if d.svg else 'webp'}"
                (out / name).write_bytes(d.svg.encode() if d.svg else d.image or b"")
                entry |= {"file": name, "alt": d.alt, "brief": d.brief, "model": d.model}
                entry |= {"prompt": d.prompt} if d.prompt else {}
                print(f"  ✓ {s.key} ({time.time() - t0:.0f} s)", flush=True)
            entry["seconds"] = round(time.time() - t0)
            done[s.key] = entry
            save()

    redo = [k for k in (redo or []) if k in done]
    for k in redo:
        old = done.pop(k)
        (out / "earlier").mkdir(exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        (out / old["file"]).rename(out / "earlier" / f"{stamp}-{old['file']}")
    todo = [(i, s) for i, s in enumerate(banner_styles.STYLES) if s in styles and s.key not in done]
    print(f"{len(todo)} of {len(styles)} styles to draw for {about['title']!r} → {out}", flush=True)
    async with anyio.create_task_group() as tg:
        for i, s in todo:
            tg.start_soon(one, i, s)
    save()
    return mpath
