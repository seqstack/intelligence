"""The rebuild: the subject wikis become one encyclopedia, built beside them and switched in at the end.

wiki_rebuild works in stages and keeps its progress in the job's output, so a pause (rate limit) or restart carries on
where it stopped:

1. seed: each original research question drafts the pages it opens (types and outlines).
2. place: every current claim is placed on a draft page, in batches.
3. shape: shape passes over all draft pages until they stop proposing changes, at most three rounds.
4. articles: every draft page is written and fact-checked, through the Message Batches API at half price when the
   month's API budget allows it, otherwise as ordinary article jobs on the subscription.
5. switch: draft pages go live; each old page becomes a redirect to the page that took most of its claims, and the
   owner's progress, recall questions, skills and banner go with it. Old article versions stay readable.

Nothing a reader sees changes until the switch. Before anything else the database is snapshotted with pg_dump to
backups/ (INTELLIGENCE_BACKUP_DIR); a rebuild that cannot take its snapshot stops before it changes anything.

article_batch writes a set of pages through the Message Batches API: one batch writes, a second one checks; the job
pauses between polls so the worker stays free.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from intelligence.db import dsn, repo
from intelligence.jobs.context import Interrupted, JobContext
from intelligence.jobs.wiki import CHECK_SCHEMA, ENC_CHECK_PROMPT
from intelligence.runtime import anthropic_api
from intelligence.services import articles, encyclopedia as enc, lessons
from intelligence.services import wiki as wiki_svc

BACKUP_DIR = Path(os.environ.get("INTELLIGENCE_BACKUP_DIR") or Path(__file__).resolve().parents[3] / "backups")
POLL = timedelta(minutes=3)
WAIT_ARTICLES = timedelta(minutes=10)
# Rough sizes for the cost estimate: characters per token, and output tokens (thinking included) per request.
CHARS_PER_TOKEN = 3.6
OUT_WRITE, OUT_CHECK = 9000, 2500
BATCH_DISCOUNT = 0.5


def _state(ctx: JobContext) -> dict[str, Any]:
    row = ctx.conn.execute("SELECT output FROM research_job WHERE id = %s", (ctx.id,)).fetchone()
    return dict(row["output"] or {})


def _save(ctx: JobContext, st: dict[str, Any]) -> None:
    ctx.update(output=st)


# --------------------------------------------------------------------------- the rebuild

async def wiki_rebuild(ctx: JobContext) -> tuple[str, str | None]:
    from intelligence.jobs import organiser
    conn = ctx.conn
    st = _state(ctx)
    st.setdefault("seeded", [])
    if "snapshot" not in st:
        st["snapshot"] = snapshot()
        st.setdefault("stage", "seed")
        _save(ctx, st)
    st.setdefault("stage", "seed")

    if st["stage"] == "seed":
        runs = conn.execute(
            """SELECT id, workspace_id, prompt, title FROM research_job WHERE kind = 'research'
               AND parent_job_id IS NULL AND status NOT IN ('draft', 'cancelled')
               AND EXISTS (SELECT 1 FROM finding f WHERE f.job_id = research_job.id AND f.review_status = 'accepted')
               ORDER BY created_at""").fetchall()
        for r in runs:
            if str(r["id"]) in st["seeded"]:
                continue
            ctx.note("rebuild.seed", run=r["title"][:120])
            res = await organiser.seed(ctx, r["prompt"], r["workspace_id"], "draft")
            st["seeded"].append(str(r["id"]))
            st.setdefault("seed_log", []).append({"run": r["title"][:120], **res})
            _save(ctx, st)
        st["stage"] = "place"
        _save(ctx, st)

    if st["stage"] == "place":
        todo = enc.unplaced(conn, "draft")
        # Per subject, so a batch's claims share their context.
        todo.sort(key=lambda c: (c["workspace_id"], str(c.get("run_id")), c["recorded_at"]))
        chunk = organiser.PLACE_BATCH * 4
        for i in range(0, len(todo), chunk):
            res = await organiser.place(ctx, todo[i:i + chunk], "draft", label="rebuild")
            for k, v in res.items():
                st.setdefault("place", {})[k] = st.get("place", {}).get(k, 0) + v
            _save(ctx, st)
        left = enc.unplaced(conn, "draft")
        if left and not st.get("place_retry"):
            st["place_retry"] = True  # claims the first pass left out get a second look, with the pages now made
            _save(ctx, st)
            res = await organiser.place(ctx, left, "draft", label="rebuild, second pass")
            st["place_second"] = res
        st["unplaced"] = len(enc.unplaced(conn, "draft"))
        st["stage"] = "shape"
        st["shape_todo"] = [str(p["id"]) for p in enc.pages(conn, "draft")]
        st["shape_round"] = 0
        _save(ctx, st)

    if st["stage"] == "shape":
        while st["shape_todo"] and st["shape_round"] < organiser.SHAPE_ROUNDS:
            todo = [x for x in st["shape_todo"] if x not in st.get("shape_done", [])]
            groups = organiser._groups(conn, todo, "draft")
            touched: list[str] = list(st.get("shape_touched", []))
            for gi, ids in enumerate(groups):
                ctx.note("organise.shape", round=st["shape_round"] + 1, group=gi + 1, of=len(groups), pages=len(ids))
                ops = await organiser._shape_group(ctx, ids, set(todo), "draft")
                for k, v in ops["tally"].items():
                    st.setdefault("shape", {})[k] = st.get("shape", {}).get(k, 0) + v
                touched += [t for t in ops["touched"] if t not in touched]
                st["shape_done"] = [*st.get("shape_done", []), *ids]
                st["shape_touched"] = touched
                _save(ctx, st)
            st["shape_round"] += 1
            st["shape_todo"], st["shape_done"], st["shape_touched"] = touched, [], []
            _save(ctx, st)
        if "top" not in st:  # shape saw one branch at a time; now the top level as a whole
            st["top"] = await organiser.top(ctx, "draft", force=True)
            _save(ctx, st)
        st["stage"] = "articles"
        st["pages"] = len(enc.pages(conn, "draft"))
        _save(ctx, st)

    if st["stage"] == "articles":
        if not st.get("articles_via"):
            ids = articles.pages_needing_articles(conn, "draft")
            est = estimate(conn, ids)
            room = anthropic_api.monthly_budget() - anthropic_api.month_spend(conn)
            via = "batch" if anthropic_api.configured() and est <= room * 0.9 else "subscription"
            st.update(articles_via=via, articles_estimate_usd=round(est, 2), api_room_usd=round(room, 2),
                      articles_total=len(ids))
            if via == "batch":
                st["article_job"] = str(repo.enqueue_job(
                    conn, ctx.ws, "Write the encyclopedia's pages through the Message Batches API",
                    kind="article_batch", title=f"Write {len(ids)} pages (Batch API)", parent_job_id=ctx.id,
                    input={"topic_ids": [str(i) for i in ids]}, actor="system"))
            else:
                for pid in ids:  # each page's job runs in its own subject, where its banner and costs belong
                    page_ws = conn.execute("SELECT workspace_id FROM topic WHERE id = %s", (pid,)).fetchone()
                    wiki_svc.enqueue_article(conn, page_ws["workspace_id"], pid, actor="system", parent=ctx.id)
            _save(ctx, st)
        left = articles.pages_needing_articles(conn, "draft")
        busy = conn.execute("""SELECT count(*) n FROM research_job WHERE parent_job_id = %s
                               AND kind IN ('topic_article', 'article_batch')
                               AND status IN ('queued','running','paused')""", (ctx.id,)).fetchone()["n"]
        st["articles_left"] = len(left)
        _save(ctx, st)
        if left and busy:
            raise Interrupted("paused", f"waiting for {len(left)} of {st['articles_total']} pages to be written",
                              datetime.now(UTC) + WAIT_ARTICLES)
        st["articles_unwritten"] = len(left)
        st["stage"] = "switch"
        _save(ctx, st)

    if st["stage"] == "switch":
        st["switch"] = switch(conn)
        st["stage"] = "done"
        _save(ctx, st)
    return "completed", (f"{st.get('pages', 0)} pages; {st.get('switch', {}).get('redirects', 0)} old pages now "
                         "redirect to them")


def estimate(conn: Any, ids: list[Any]) -> float:
    """What writing and checking these pages through the Batch API would cost, roughly."""
    p_in, p_out, _ = anthropic_api.PRICES[anthropic_api.DEFAULT_MODEL]
    total = 0.0
    for pid in ids:
        b = articles.build(conn, pid)
        if b is None:
            continue
        tin = len(b["prompt"]) / CHARS_PER_TOKEN
        check_in = (len(b["claims_text"]) + 4 * len(b["prompt"]) / 3) / CHARS_PER_TOKEN
        total += ((tin + check_in) * p_in + (OUT_WRITE + OUT_CHECK) * p_out) / 1e6 * BATCH_DISCOUNT
    return total


def switch(conn: Any) -> dict[str, Any]:
    """Drafts go live; every old page redirects to the draft page that took most of its claims."""
    drafts = enc.pages(conn, "draft")
    if not drafts:
        return {"redirects": 0, "reason": "no draft pages"}
    on: dict[Any, Counter] = {}
    for r in conn.execute(
            """SELECT ct.claim_id, ct.topic_id FROM claim_topic ct JOIN topic t ON t.id = ct.topic_id
               WHERE t.type_key IS NOT NULL AND t.status = 'draft'"""):
        on.setdefault(r["claim_id"], Counter())[r["topic_id"]] += 1
    old_pages = conn.execute(
        "SELECT * FROM topic WHERE type_key IS NULL AND kind = 'topic' AND status = 'live'").fetchall()
    redirects, by_title = 0, 0
    with conn.transaction():
        for o in old_pages:
            votes: Counter = Counter()
            for r in conn.execute("SELECT claim_id FROM claim_topic WHERE topic_id = %s", (o["id"],)):
                votes.update(on.get(r["claim_id"], Counter()))
            if votes:
                new = votes.most_common(1)[0][0]
            else:
                found = enc.candidates(conn, [f"{o['title']}: {o['summary']}"], "draft", k=1)[0]
                if not found:
                    continue
                new = found[0]
                by_title += 1
            new_row = conn.execute("SELECT banner_id FROM topic WHERE id = %s", (new,)).fetchone()
            if o["banner_id"] and new_row and not new_row["banner_id"]:
                conn.execute("UPDATE topic_banner SET topic_id = %s WHERE id = %s", (new, o["banner_id"]))
                conn.execute("UPDATE topic SET banner_id = %s, banner_locked = %s WHERE id = %s",
                             (o["banner_id"], o["banner_locked"], new))
                conn.execute("UPDATE topic SET banner_id = NULL WHERE id = %s", (o["id"],))
            enc.redirect(conn, o["id"], new, "rebuilt as one encyclopedia", actor="rebuild", move=False)
            conn.execute("DELETE FROM claim_topic WHERE topic_id = %s", (o["id"],))
            redirects += 1
        live = conn.execute("UPDATE topic SET status = 'live' WHERE type_key IS NOT NULL AND status = 'draft'").rowcount
        repo.audit(conn, "rebuild", "encyclopedia.switched", "encyclopedia", "all", live=live, redirects=redirects)
    return {"live": live, "redirects": redirects, "matched_by_title": by_title}


def snapshot(conninfo: str | None = None) -> str:
    """pg_dump the whole database (custom format) to BACKUP_DIR; returns the file's path. Restore with
    pg_restore --clean --if-exists -d intelligence <file>, with the app stopped."""
    exe = shutil.which("pg_dump")
    if exe is None:
        raise RuntimeError("pg_dump is not on PATH, so the rebuild cannot snapshot the database first")
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    out = BACKUP_DIR / f"before-rebuild-{datetime.now(UTC):%Y%m%d-%H%M%S}.dump"
    subprocess.run([exe, "--format=custom", f"--file={out}", f"--dbname={conninfo or dsn()}"],
                   check=True, capture_output=True, timeout=1800)
    return str(out)


def start(conn: Any, ws: str, actor: str = "owner") -> Any:
    """Queue a rebuild (one at a time)."""
    busy = conn.execute("SELECT id FROM research_job WHERE kind = 'wiki_rebuild' "
                        "AND status IN ('queued','running','paused')").fetchone()
    if busy:
        return busy["id"]
    return repo.enqueue_job(conn, ws, "Rebuild the wikis as one encyclopedia", kind="wiki_rebuild",
                            title="Rebuild as one encyclopedia", input={}, actor=actor)


# --------------------------------------------------------------------------- writing through the Batch API

def _request(custom_id: str, prompt: str, schema: dict[str, Any], max_tokens: int) -> dict[str, Any]:
    return {"custom_id": custom_id, "params": {
        "model": anthropic_api.DEFAULT_MODEL, "max_tokens": max_tokens,
        "output_config": {"effort": "medium", "format": {"type": "json_schema", "schema": schema}},
        "messages": [{"role": "user", "content": prompt}]}}


async def _submit(ctx: JobContext, st: dict[str, Any], phase: str, requests: list[dict[str, Any]]) -> None:
    anthropic_api.check_budget(ctx.conn)
    batch = await anthropic_api.client().messages.batches.create(requests=requests)
    st.update(phase=phase, batch_id=batch.id, submitted=len(requests),
              submitted_at=datetime.now(UTC).isoformat())
    _save(ctx, st)
    ctx.note("batch.submitted", phase=phase, requests=len(requests), batch_id=batch.id)


async def _results(ctx: JobContext, st: dict[str, Any]) -> dict[str, Any] | None:
    """The batch's results by custom_id once it has ended, else None. Adds what it cost to the job."""
    cl = anthropic_api.client()
    batch = await cl.messages.batches.retrieve(st["batch_id"])
    if batch.processing_status != "ended":
        return None
    out: dict[str, Any] = {}
    cost, tokens = 0.0, Counter()
    async for r in await cl.messages.batches.results(st["batch_id"]):
        if r.result.type != "succeeded":
            out[r.custom_id] = {"error": r.result.type}
            continue
        msg = r.result.message
        cost += anthropic_api.cost_usd(msg.model, msg.usage) * BATCH_DISCOUNT
        tokens.update(anthropic_api.usage_dict(msg.usage))
        if msg.stop_reason in ("refusal", "max_tokens"):
            out[r.custom_id] = {"error": msg.stop_reason}
            continue
        text = next((b.text for b in msg.content if b.type == "text"), "")
        try:
            out[r.custom_id] = {"json": json.loads(text)}
        except json.JSONDecodeError:
            out[r.custom_id] = {"error": "unreadable"}
    spent = round(float(st.get("cost_usd") or 0) + cost, 4)
    st["cost_usd"] = spent
    st.setdefault("tokens", {})
    for k, v in tokens.items():
        st["tokens"][k] = st["tokens"].get(k, 0) + v
    ctx.update(notional_cost_usd=spent, usage={"via": "api", "batch": True, **st["tokens"]})
    return out


async def article_batch(ctx: JobContext) -> tuple[str, str | None]:
    conn = ctx.conn
    st = _state(ctx)
    ids = [x for x in (ctx.job["input"] or {}).get("topic_ids") or []]
    st.setdefault("phase", "new")

    if st["phase"] == "new":
        reqs = []
        for pid in ids:
            b = articles.build(conn, pid)
            if b is not None:
                reqs.append(_request(str(pid), b["prompt"], articles.ARTICLE_SCHEMA, 32000))
        if not reqs:
            return "completed", "no page needed writing"
        await _submit(ctx, st, "write", reqs)

    if st["phase"] == "write":
        res = await _results(ctx, st)
        if res is None:
            raise Interrupted("paused", f"the Batch API is writing {st['submitted']} pages", datetime.now(UTC) + POLL)
        written, failed, checks = [], [], []
        for pid, r in res.items():
            b = articles.build(conn, pid)
            if b is None or "json" not in r:
                failed.append(pid)
                continue
            lede, body, lesson, research = articles.clean(r["json"], b)
            if not body:
                failed.append(pid)
                continue
            lesson["check"] = {"status": "unchecked", "reason": "the fact check is running"}
            articles.save(conn, pid, b, lede, body, lesson, research, job_id=ctx.id)
            written.append(pid)
            checks.append(_request(pid, ENC_CHECK_PROMPT.format(
                claims=b["claims_text"], lesson=articles.check_text(lede, body, lesson)), CHECK_SCHEMA, 16000))
        st.update(written=written, failed=failed)
        _save(ctx, st)
        if failed:  # pages the batch couldn't write are written one by one on the subscription
            for pid in failed:
                wiki_svc.enqueue_article(conn, ctx.ws, pid, actor="system", parent=ctx.job["parent_job_id"] or ctx.id)
        if not checks:
            return "completed", f"no page was written; {len(failed)} handed to the subscription"
        await _submit(ctx, st, "check", checks)

    if st["phase"] == "check":
        res = await _results(ctx, st)
        if res is None:
            raise Interrupted("paused", f"the Batch API is checking {st['submitted']} pages", datetime.now(UTC) + POLL)
        fixed = 0
        for pid, r in res.items():
            art = conn.execute("SELECT * FROM topic_article WHERE topic_id = %s ORDER BY version DESC LIMIT 1",
                               (pid,)).fetchone()
            if art is None:
                continue
            lesson = art["lesson"] or {}
            if "json" in r:
                lede, body, lesson, record = lessons.apply_check(art["lede"], art["body_md"], lesson,
                                                                 r["json"].get("issues") or [],
                                                                 len(art["claim_version_ids"]))
                lesson["check"] = record
                fixed += len(record["fixed"])
            else:
                lede, body = art["lede"], art["body_md"]
                lesson["check"] = {"status": "unchecked", "reason": "the fact check did not finish"}
            from psycopg.types.json import Jsonb
            conn.execute("UPDATE topic_article SET lede = %s, body_md = %s, lesson = %s WHERE id = %s",
                         (lede, body, Jsonb(lesson), art["id"]))
        st.update(phase="done", checked=len(res), sentences_fixed=fixed)
        _save(ctx, st)
    return "completed", (f"wrote {len(st.get('written', []))} pages for ${st.get('cost_usd', 0):.2f}"
                         + (f"; {len(st['failed'])} handed to the subscription" if st.get("failed") else ""))
