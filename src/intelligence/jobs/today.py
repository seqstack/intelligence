"""The day's facts for the Today page: Claude picks the most memorable verified claims from a shortlist.

Facts stay claims word for word; Claude only chooses them and names the figure each turns on, which must appear in
the claim's text. The picks are the job's output, read by services.today for that day.
"""
from __future__ import annotations

from datetime import date
from typing import Any

from intelligence.jobs.context import Interrupted, JobContext, S, obj, structured_profile
from intelligence.services import today

PICKS = 7

SCHEMA = obj({"picks": {"type": "array", "items": obj({"ref": S, "figure": S, "why": S})}})

PROMPT = """You choose the facts of the day for a personal encyclopedia's front page. Below are verified claims, each
with a reference. Pick the {n} a curious reader would most enjoy learning and remember afterwards: surprising,
concrete, about a turning point, a first, a record or a striking number. Prefer variety across areas. Skip prices,
company revenue and deals, product specifications, benchmark error rates and bare definitions.

For each pick give ref, figure (the short figure the fact turns on, copied exactly from the claim's text, such as
"1976", "38%" or "7,000 sodium atoms") and why (a few words on why it is memorable).

Claims:
{claims}"""


async def today_facts(ctx: JobContext) -> tuple[str, str | None]:
    conn = ctx.conn
    day = (ctx.job["input"] or {}).get("day")
    pool = today.shortlist(conn, day=date.fromisoformat(day) if day else None)
    if not pool:
        return "completed", "no verified claim with a figure yet"
    refs = {f"c{i}": c for i, c in enumerate(pool)}
    lines = "\n".join(f"[{k}] ({c['subject']} · {c['page']}) {c['statement']}" for k, c in refs.items())
    o = await ctx.session(PROMPT.format(n=PICKS, claims=lines),
                          structured_profile("today_facts", SCHEMA, max_turns=2, budget=0.5, effort="low"))
    ctx.ensure(o)
    picks: list[dict[str, Any]] = []
    for p in (o.result.structured_output or {}).get("picks") or []:
        c = refs.get((p.get("ref") or "").strip())
        fig = (p.get("figure") or "").strip()
        if c is None or any(x["claim_id"] == str(c["claim_id"]) for x in picks):
            continue
        if not fig or fig not in c["statement"]:
            fig = today.figure(c["statement"]) or ""
        if fig:
            picks.append({"claim_id": str(c["claim_id"]), "topic_id": str(c["topic_id"]), "figure": fig,
                          "why": (p.get("why") or "")[:120]})
    if not picks:
        raise Interrupted("failed", "no usable picks came back")
    ctx.update(output={"day": day, "picks": picks[:PICKS]})
    today.enqueue_art(conn, ctx.ws, picks[:PICKS], parent=ctx.id)
    return "completed", None


async def fact_art(ctx: JobContext) -> tuple[str, str | None]:
    """Draw one fact of the day for its card: the fact itself, in a style not used for the last few facts."""
    from intelligence.jobs import wiki as wiki_job
    from intelligence.services import banner_styles

    conn, inp = ctx.conn, ctx.job["input"] or {}
    c = conn.execute(
        """SELECT cv.statement, t.title AS page, t.summary FROM claim_version cv JOIN topic t ON t.id = %s
           WHERE cv.claim_id = %s ORDER BY cv.version DESC LIMIT 1""",
        (inp.get("topic_id"), inp.get("claim_id"))).fetchone()
    if c is None:
        raise Interrupted("failed", "fact not found")
    if today.art(conn, inp["claim_id"]):
        return "completed", "this fact already has a picture"
    excluded = (ctx.workspace.get("config") or {}).get("banner_styles_excluded") or []
    style = banner_styles.pick(today.recent_art_styles(conn), excluded)
    subject = {"title": c["page"], "summary": c["summary"] or "", "lede": f"The fact to illustrate: {c['statement']}",
               "claims": f"- {c['statement']}"}
    d = await wiki_job.draw_banner(ctx.session, ctx.ensure, style, subject, wiki_job.FACT)
    aid = today.store_art(conn, inp["claim_id"], style_key=style.key, svg=d.svg, image=d.image, prompt=d.prompt,
                          brief=d.brief, alt=d.alt, model=d.model, job_id=ctx.id)
    ctx.update(output={"claim_id": inp["claim_id"], "art_id": str(aid), "style": style.key,
                       "renderer": style.renderer, "bytes": len(d.svg or d.image or b"")}
               | ({"image_prompt": d.prompt} if d.prompt else {}))
    return "completed", None
