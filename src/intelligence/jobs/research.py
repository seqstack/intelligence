"""Research, maintenance and independent verification jobs (design §3, §4)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from intelligence.db import repo
from intelligence.jobs.context import Interrupted, JobContext, S, enum, obj, structured_profile
from intelligence.mcp_tools import SERVER_NAME, VERDICT_SCHEMA, make_server, make_verdict_server, tool_name
from intelligence.profiles import build_profile, build_prompt, profile_snapshot, report_after_notes
from intelligence.services import inbox, knowledge
from intelligence.services.knowledge import mark_duplicates
from intelligence.services.notes import NoteBox
from intelligence.stager import PgStager

VERIFY_BATCH = 12


async def research(ctx: JobContext) -> tuple[str, str | None]:
    job, conn = ctx.job, ctx.conn
    stager = PgStager(conn, ctx.id, ctx.ws)

    def emit_mcp(type_: str, data: dict[str, Any]) -> None:
        repo.audit(conn, f"agent:{ctx.id}", type_, "research_job", ctx.id, **data)

    job = {**job, "mode": job["mode"] or "quick"}
    # Near the subscription limit new multi-agent runs are refused. An auto run then works alone instead of waiting.
    alone = (job["mode"] == "auto" and not ctx.monitor.preflight(multi_agent=True)[0]
             and ctx.monitor.preflight(multi_agent=False)[0])
    profile = build_profile(job, {SERVER_NAME: make_server(stager, emit_mcp)}, alone=alone)
    repo.update_job(conn, ctx.id, profile=profile_snapshot(profile), model=profile.model,
                    status_reason="working alone: close to the subscription limit" if alone else None)
    box = NoteBox(conn, ctx.id, alone=not profile.multi_agent)
    o = await ctx.session(build_prompt(job, ctx.workspace, alone=alone, notes=[n["text"] for n in box.given]), profile,
                          notes=box)
    ok = ctx.ensure(o, allow_error=True)
    report = report_after_notes([*o.finished_texts, o.final_text]) if o.events_of("note.read") else o.final_text
    if report:
        repo.save_report(conn, ctx.id, ctx.ws, report)
        from intelligence.jobs.converse import report_ready
        report_ready(conn, job)
    staged = conn.execute("SELECT count(*) n FROM finding WHERE job_id = %s", (ctx.id,)).fetchone()["n"]
    if not ok and not staged:
        ctx.ensure(o)  # raises failed / retry
    dups = mark_duplicates(conn, ctx.id)
    repo.update_job(conn, ctx.id, output={"findings": staged, "duplicates_marked": dups,
                                          "partial": not ok, "terminal": o.result.subtype if o.result else None})
    if job["kind"] == "maintenance":
        conn.execute("UPDATE domain_watch SET last_job_id = %s WHERE id = %s",
                     (ctx.id, (job["input"] or {}).get("watch_id")))
    if not staged:
        return "review_ready", "completed without staged findings"
    if (ctx.workspace.get("config") or {}).get("auto_verify", True):
        repo.enqueue_job(conn, ctx.ws, f"Verify findings of: {job['title']}", kind="verification",
                         parent_job_id=ctx.id, input={"parent_job_id": str(ctx.id)}, actor="system",
                         title=f"Verify: {job['title'][:100]}")
        return "verifying", None if ok else f"partial: {o.result.subtype if o.result else 'no result'}"
    inbox.add(conn, ctx.ws, "maintenance" if job["kind"] == "maintenance" else "findings", "research_job", ctx.id,
              f"Review {staged} findings: {job['title'][:100]}")
    return "review_ready", None if ok else "partial result"


VERIFY_SCHEMA = obj({"verdicts": {"type": "array", "items": VERDICT_SCHEMA}})

VERIFY_PROMPT = """You are an independent evidence verifier. You did not write these findings. For each finding,
fetch its cited sources and check: does the source exist and match the locator, does it support the statement as
written (not a broader or stronger version), and is there any sign of retraction, withdrawal or obvious
contradiction? Be strict: agreement between agents is not evidence. Use WebSearch only to locate a moved source
or check for retractions.

Verdicts: supported | partially_supported (give corrected_statement that the source does support) | unsupported |
contradicted | source_unavailable. Leave corrected_statement empty unless partially_supported.
WebFetch can't read most PDFs: for a cited PDF use read_pdf with the locator's pages (or a query for the passage).
Use source_unavailable only when the source truly can't be read, not because WebFetch failed on a PDF.
A statement framed around its source ("Goode reports that in Coates's study…", "According to the CIVJ…") that the
source supports is a fact about its subject: put that fact in restated ("Vin jaune ages at least six years…"), with
the attribution dropped, and write any corrected_statement the same way. Leave restated "" otherwise.
Classify each cited URL's source_type and give its title as printed there (ask for the title when you fetch it;
leave it empty if you did not see one, never guess). Give each URL's relation to the statement that will be
published (corrected_statement or restated if you give one, else the statement): supports, challenges (it
contradicts or limits that statement) or context. The relation shown next to the evidence below was set by the
researcher and is often wrong; judge it afresh, against the statement, not against a popular view it corrects.

Work through the findings in order, taking those that share a source together. Call record_verdict for a finding as
soon as you have decided it: the owner follows your progress live, so do not save verdicts up for the end. When
every finding_id has a verdict, finish. Your final output lists only verdicts you could not record; normally that
is an empty list.

Findings:
{findings}"""


MATCH_BATCH = 15

MATCH_SCHEMA = obj({"matches": {"type": "array", "items": obj({
    "finding_id": S, "claim": S, "relation": enum("same", "updates", "new"), "reason": S})}})

MATCH_PROMPT = """New findings have been verified and are about to join a knowledge base. Each is listed with the
existing claims most like it. Decide for each finding how it relates to those claims, so the knowledge base updates
what it knows instead of piling up near-copies.

- same: the finding means exactly what one existing claim says, no more and no less: a rewording with the same
  scope, numbers, conditions and certainty. Its sources will be added to that claim as support for the claim's own
  wording, which stays. If the finding covers only part of the claim, or says more, or is less or more certain,
  it is not the same.
- updates: the finding is a better version of one existing claim about the same specific thing, and that claim's
  wording should no longer stand on its own: a newer figure or date, a correction, a more precise or properly
  qualified statement, a changed status (a product discontinued, a rule replaced). The finding's wording replaces
  the claim's.
- new: anything else. That includes a different fact on the same subject, a broader or narrower fact that both
  deserve to stay, and a finding that disagrees with a claim without being clearly newer or better grounded:
  disagreements are kept side by side so the reader sees both.
When unsure, choose new. claim: the ref (e.g. K3) of the claim for same or updates, "" for new. Choose only among
the claims listed under that finding. reason: one short sentence.

Findings:
{findings}"""


async def match_existing(ctx: JobContext, parent_id: Any) -> dict[str, int]:
    """Before auto-publishing, decide for each publishable finding whether it repeats or updates a current claim.
    Findings with no similar claim are new without asking; if the session fails they are published as new."""
    conn = ctx.conn
    todo = []
    for f in knowledge.publishable_findings(conn, parent_id):
        cands = knowledge.claim_candidates(conn, ctx.ws, f["text"])
        if cands:
            todo.append((f, cands))
        else:
            knowledge.record_match(conn, f["id"], {"relation": "new", "reason": "no similar claim"})
    tally = {"same": 0, "updates": 0, "new": 0}
    for i in range(0, len(todo), MATCH_BATCH):
        batch = todo[i:i + MATCH_BATCH]
        refs: dict[str, Any] = {}
        ref_of: dict[str, str] = {}
        lines = []
        for f, cands in batch:
            lines.append(f"- finding_id: {f['id']}\n  finding: {f['text']}\n  existing claims:")
            for c in cands:
                r = ref_of.setdefault(str(c["claim_id"]), f"K{len(ref_of) + 1}")
                refs[r] = c["claim_id"]
                lines.append(f"    {r} (recorded {c['recorded_at']:%Y-%m-%d}): {c['statement']}")
        o = await ctx.session(MATCH_PROMPT.format(findings="\n".join(lines)),
                              structured_profile("claim_match", MATCH_SCHEMA, max_turns=3, budget=1.0))
        if not ctx.ensure(o, allow_error=True):
            continue
        allowed = {str(f["id"]): {ref_of[str(c["claim_id"])] for c in cands} for f, cands in batch}
        for m in ((o.result.structured_output if o.result else None) or {}).get("matches", []):
            fid, ref, rel = m.get("finding_id"), (m.get("claim") or "").strip(), m.get("relation")
            if fid not in allowed:
                continue
            if rel not in ("same", "updates") or ref not in allowed[fid]:
                rel, ref = "new", ""
            knowledge.record_match(conn, fid, {"relation": rel, "claim_id": str(refs[ref]) if ref else None,
                                               "reason": (m.get("reason") or "")[:300], "job_id": str(ctx.id)})
            allowed.pop(fid)
            tally[rel] += 1
    if todo:
        ctx.note("check.matched", **tally)
    return tally


async def verification(ctx: JobContext) -> tuple[str, str | None]:
    parent_id = (ctx.job["input"] or {}).get("parent_job_id")
    try:
        return await _verify(ctx, parent_id)
    except Interrupted as e:
        if e.status in ("failed", "cancelled"):  # paused and retried checks carry on later
            knowledge.check_ended(ctx.conn, parent_id, "stopped" if e.status == "cancelled" else "failed")
        raise
    except Exception:
        knowledge.check_ended(ctx.conn, parent_id, "failed")
        raise


async def _verify(ctx: JobContext, parent_id: Any) -> tuple[str, str | None]:
    conn = ctx.conn
    if (ctx.job["input"] or {}).get("retry"):
        reopened = knowledge.reopen_deferred(conn, parent_id)
        ctx.note("check.retry", findings=reopened)
        if not reopened:
            return "completed", "nothing left to check again"
    rows = conn.execute(
        """SELECT f.id, f.statement, json_agg(json_build_object('url', s.url, 'locator', e.locator,
                  'relation', e.relation, 'excerpt', e.excerpt)) AS evidence
           FROM finding f JOIN finding_bundle b ON b.id = f.bundle_id
                LEFT JOIN finding_evidence e ON e.finding_id = f.id LEFT JOIN source s ON s.id = e.source_id
           WHERE f.job_id = %s AND f.duplicate_of IS NULL AND f.verification IS NULL
           GROUP BY f.id, b.staged_at ORDER BY b.staged_at, f.ordinal""", (parent_id,)).fetchall()
    for i in range(0, len(rows), VERIFY_BATCH):
        batch = rows[i:i + VERIFY_BATCH]
        ids = {str(r["id"]) for r in batch}
        done: set[str] = set()

        def record(v: dict[str, Any], ids: set[str] = ids, done: set[str] = done) -> str | None:
            if v.get("finding_id") not in ids:
                return "unknown finding_id: use one from the list you were given"
            if v["verdict"] == "partially_supported" and not (v.get("corrected_statement") or "").strip():
                return "partially_supported needs a corrected_statement that the source does support"
            knowledge.save_verdict(conn, ctx.ws, ctx.id, v)
            done.add(v["finding_id"])
            return None

        text = "\n".join(
            f"- finding_id: {r['id']}\n  statement: {r['statement']}\n  evidence: "
            + "; ".join(f"{e['url']} [{e['locator']}] ({e['relation']})" for e in r["evidence"] if e["url"])
            for r in batch)
        profile = structured_profile("verification", VERIFY_SCHEMA, tools=["WebFetch", "WebSearch"],
                                     max_turns=60, budget=2.5, mcp_servers={SERVER_NAME: make_verdict_server(record)},
                                     extra_allowed=[tool_name("record_verdict"), tool_name("read_pdf")])
        ctx.note("check.batch", findings=[str(r["id"]) for r in batch])
        o = await ctx.session(VERIFY_PROMPT.format(findings=text), profile)
        ok = ctx.ensure(o, allow_error=True)
        for v in ((o.result.structured_output if o.result else None) or {}).get("verdicts", []):
            if v.get("finding_id") in ids - done:
                knowledge.save_verdict(conn, ctx.ws, ctx.id, v)
                done.add(v["finding_id"])
        if not ok and not done:
            ctx.ensure(o)  # raises failed / retry; what earlier batches decided is kept
    tally = {r["v"]: r["n"] for r in conn.execute(
        "SELECT verification->>'verdict' AS v, count(*) AS n FROM finding WHERE job_id = %s "
        "AND verification->>'job_id' = %s GROUP BY 1 ORDER BY 2 DESC", (parent_id, str(ctx.id)))}
    checked = sum(tally.values())
    parent = repo.get_job(conn, parent_id)
    reason = f"verified {checked} findings: " + ", ".join(f"{n} {v.replace('_', ' ')}" for v, n in tally.items())
    published = None
    if knowledge.auto_publish_enabled(conn, ctx.ws):
        await match_existing(ctx, parent_id)
        published = knowledge.auto_publish(conn, parent_id)
        reason += f" · published {published['published']}, not published {published['not_published']}"
        if published.get("deferred"):
            reason += f", {published['deferred']} to check again later (source couldn't be read)"
        if published["revised"] or published["corroborated"]:
            reason += (f" ({published['revised']} updated existing claims,"
                       f" {published['corroborated']} confirmed existing claims)")
    left = published["left_for_owner"] if published else checked or len(rows)
    if parent and parent["status"] == "verifying":
        repo.update_job(conn, parent_id, status="review_ready" if left else "published",
                        finished_at=datetime.now(UTC), status_reason=reason)
    if left:
        inbox.add(conn, ctx.ws, "maintenance" if parent and parent["kind"] == "maintenance" else "findings",
                  "research_job", parent_id, f"Review findings: {parent['title'][:100] if parent else parent_id}",
                  verification=tally)
    repo.update_job(conn, ctx.id, output={"checked": checked, "verdicts": tally,
                                          **({"auto_publish": published} if published else {})})
    return "completed", None
