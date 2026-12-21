"""Re-check a claim the owner challenged: read its sources again, look for newer ones, give a verdict.

The verifier is independent of the claim's history: it is told what the owner doubts, but not what to find.
The verdict never changes the claim; it waits for the owner (services.flags.resolve).
"""

from __future__ import annotations

from datetime import UTC, datetime

from intelligence.jobs.context import B, JobContext, S, enum, obj, structured_profile
from intelligence.services import flags, knowledge

RECHECK_SCHEMA = obj({
    "verdict": enum("still_supported", "narrower", "contradicted", "outdated", "source_unavailable"),
    "note": S,
    "suggested_statement": S,
    "sources_checked": {"type": "array", "items": obj({"url": S, "finding": S, "quote": S})},
    "newer_sources": {"type": "array", "items": obj({"url": S, "title": S, "what_it_says": S})},
    "retraction_or_withdrawal_found": B,
})

RECHECK_PROMPT = """You are an independent evidence verifier. The owner of a knowledge base challenged one of their
claims. Check it again from scratch: fetch each cited source and read what it says now, then search for newer or
better sources (official documentation first) that confirm, narrow or contradict it. Agreement between agents is
not evidence; only sources are.

Claim: {statement}
{limitations}Recorded: {recorded}
The owner marked it as {label}.{note}{quote}

Cited evidence:
{evidence}

Verdicts:
- still_supported: the sources support the statement as written today.
- narrower: true only with a narrower scope or extra condition; give suggested_statement that the sources support.
- contradicted: current sources say otherwise; give suggested_statement if a correct version is clear.
- outdated: it was true but has changed since it was recorded; give suggested_statement for the current state.
- source_unavailable: the sources cannot be read and nothing else settles it. WebFetch can't read most PDFs: read a
  cited PDF with read_pdf before deciding it can't be read.
note: two or three plain sentences for the owner: what you checked and what you found. No hedging filler.
sources_checked: one entry per source you read, with a short quote of the passage that decides it.
newer_sources: only sources you actually read. Leave suggested_statement empty when none is needed."""


async def recheck(ctx: JobContext) -> tuple[str, str | None]:
    conn, inp = ctx.conn, ctx.job["input"] or {}
    flag = conn.execute("SELECT * FROM claim_flag WHERE id = %s", (inp.get("flag_id"),)).fetchone()
    if not flag:
        return "completed", "the flag was removed"
    if flag["status"] == "resolved":
        return "completed", "the owner settled the flag before the re-check ran"
    cur = knowledge.current_version(conn, flag["claim_id"])
    ev = conn.execute(
        """SELECT s.url, e.locator, e.relation, e.excerpt FROM evidence_link e JOIN source s ON s.id = e.source_id
           WHERE e.claim_version_id = %s""", (cur["id"],)).fetchall()
    prompt = RECHECK_PROMPT.format(
        statement=cur["statement"],
        limitations=f"Limitations: {'; '.join(cur['limitations'])}\n" if cur.get("limitations") else "",
        recorded=cur["recorded_at"].date().isoformat(), label=flags.KINDS[flag["kind"]],
        note=f"\nThe owner's note: {flag['note']}" if flag["note"] else "",
        quote=f"\nThe sentence they challenged: \"{flag['quote']}\"" if flag["quote"] else "",
        evidence="\n".join(f"- {e['url']} [{e['locator'] or 'no locator'}] ({e['relation']})"
                           + (f": \"{e['excerpt'][:300]}\"" if e["excerpt"] else "") for e in ev) or "- none recorded")
    from intelligence.mcp_tools import SERVER_NAME, make_pdf_server, tool_name
    profile = structured_profile("recheck", RECHECK_SCHEMA, tools=["WebFetch", "WebSearch"], max_turns=30, budget=1.5,
                                 mcp_servers={SERVER_NAME: make_pdf_server()}, extra_allowed=[tool_name("read_pdf")])
    o = await ctx.session(prompt, profile)
    ctx.ensure(o)
    out = o.result.structured_output or {}
    out = {**out, "claim_version_id": str(cur["id"]), "at": datetime.now(UTC).isoformat()}
    ctx.update(output=out)
    flags.record_result(conn, flag["id"], out)
    return "completed", f"re-check: {out.get('verdict', 'no verdict').replace('_', ' ')}"
