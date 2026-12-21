"""Check again how each source bears on its claim, for claims with no source labelled as backing them.

Researchers labelled a source 'challenges' when it contradicted a popular view the claim corrects, not the claim
itself, so well-supported claims showed no backing source. This reads each such claim with its sources, the
verifier's note and the quoted passages (fetching a source only when they don't settle it) and sets the relation
afresh. It only relabels: wording, confidence and status stay as they are.
"""

from __future__ import annotations

from typing import Any

import psycopg

from intelligence.db import repo
from intelligence.jobs.context import JobContext, S, enum, obj, structured_profile

BATCH = 8

SCHEMA = obj({"claims": {"type": "array", "items": obj({
    "ref": S,
    "sources": {"type": "array", "items": obj({"url": S, "relation": enum("supports", "challenges", "context"),
                                               "why": S})},
})}})

PROMPT = """Each claim below is published in a knowledge base with the sources it was checked against. The label
on each source (supports, challenges, context) was set by the researcher and is often wrong: a source was marked
'challenges' when it contradicted a popular view that the claim corrects, although it backs the claim itself.

For every source of every claim, give its relation to the claim's statement as written:
- supports: the source backs the statement (or a part of it that the source is cited for).
- challenges: the source contradicts the statement or limits it.
- context: background that neither backs nor contradicts it.
Judge against the statement only. Decide from the verifier's note and the quoted passage when they settle it;
fetch the source only when they don't (WebFetch can't read most PDFs: use read_pdf). If a source can't be read and
nothing settles it, keep its current label. why: a few words, e.g. "gives the 18% share for 2018".

{claims}"""


def candidates(conn: psycopg.Connection, skip: list[str] | None = None) -> list[dict[str, Any]]:
    """Live claims whose current version has sources but none labelled as backing it."""
    return conn.execute(
        """WITH cur AS (SELECT DISTINCT ON (claim_id) * FROM claim_version ORDER BY claim_id, version DESC)
           SELECT cur.claim_id, cur.id AS version_id, cur.statement, cur.limitations,
                  cur.derived_from_finding_id AS finding_id, f.verification->>'note' AS note,
                  json_agg(json_build_object('url', s.url, 'title', s.title, 'locator', e.locator,
                           'relation', e.relation, 'excerpt', e.excerpt) ORDER BY s.url) AS evidence
           FROM cur JOIN evidence_link e ON e.claim_version_id = cur.id JOIN source s ON s.id = e.source_id
                LEFT JOIN finding f ON f.id = cur.derived_from_finding_id
           WHERE cur.status IN ('provisional', 'reviewed') AND NOT (cur.claim_id::text = ANY(%s))
           GROUP BY cur.claim_id, cur.id, cur.statement, cur.limitations, cur.derived_from_finding_id, f.verification
           HAVING bool_and(e.relation <> 'supports')
           ORDER BY cur.claim_id""", (skip or [],)).fetchall()


def enqueue_once(conn: psycopg.Connection) -> Any:
    """Queue the relabelling once, after the upgrade that brought it, if any claim needs it."""
    from intelligence.services import subjects

    if conn.execute("SELECT 1 FROM research_job WHERE kind = 'relabel' LIMIT 1").fetchone():
        return None
    n = len(candidates(conn))
    if not n:
        return None
    return repo.enqueue_job(conn, subjects.main(conn)["id"], f"Check how sources bear on {n} claims",
                            kind="relabel", title=f"Check source labels on {n} claims with no backing source",
                            actor="system")


def _text(i: int, c: dict[str, Any]) -> str:
    lines = [f"[c{i}] {c['statement']}"]
    if c["limitations"]:
        lines.append(f"  limits: {'; '.join(c['limitations'])}")
    if c["note"]:
        lines.append(f"  verifier's note: {c['note'][:1200]}")
    for e in c["evidence"]:
        head = f"  - {e['url']}" + (f" ({e['title']})" if e.get("title") else "")
        head += f" [{e['locator'] or 'no locator'}] labelled {e['relation']}"
        lines.append(head + (f": \"{e['excerpt'][:400]}\"" if e.get("excerpt") else ""))
    return "\n".join(lines)


def apply(conn: psycopg.Connection, claim: dict[str, Any], sources: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Set the new labels on the claim's current version (and the finding it came from); return what changed."""
    known = {repo.canonical_url(e["url"]): e["relation"] for e in claim["evidence"]}
    changed = []
    for s in sources:
        url = repo.canonical_url(s.get("url") or "")
        rel = s.get("relation")
        if url not in known or rel not in ("supports", "challenges", "context") or known[url] == rel:
            continue
        for table, col, key in (("evidence_link", "claim_version_id", claim["version_id"]),
                                ("finding_evidence", "finding_id", claim["finding_id"])):
            if key:
                conn.execute(f"""UPDATE {table} e SET relation = %s FROM source s
                                 WHERE e.{col} = %s AND s.id = e.source_id AND s.canonical_url = %s""",
                             (rel, key, url))
        changed.append({"url": s["url"], "from": known[url], "to": rel, "why": s.get("why", "")})
    if changed:
        repo.audit(conn, "verifier", "claim.relabelled", "claim", claim["claim_id"], changes=changed)
    return changed


async def relabel(ctx: JobContext) -> tuple[str, str | None]:
    from intelligence.mcp_tools import SERVER_NAME, make_pdf_server, tool_name

    conn = ctx.conn
    out = dict(ctx.job.get("output") or {})
    done: list[str] = list(out.get("done") or [])  # kept across pauses, so a resumed run goes on where it stopped
    claims = candidates(conn, done)
    for i in range(0, len(claims), BATCH):
        batch = claims[i:i + BATCH]
        refs = {f"c{n}": c for n, c in enumerate(batch, 1)}
        profile = structured_profile("relabel", SCHEMA, tools=["WebFetch"], max_turns=40, budget=1.5,
                                     mcp_servers={SERVER_NAME: make_pdf_server()},
                                     extra_allowed=[tool_name("read_pdf")])
        o = await ctx.session(PROMPT.format(claims="\n\n".join(_text(n, c) for n, c in enumerate(batch, 1))),
                              profile)
        ctx.ensure(o)
        for r in ((o.result.structured_output if o.result else None) or {}).get("claims", []):
            c = refs.get((r.get("ref") or "").strip("[] "))
            if c is None:
                continue
            with conn.transaction():
                changes = apply(conn, c, r.get("sources") or [])
            out["relabelled"] = out.get("relabelled", 0) + len(changes)
        done += [str(c["claim_id"]) for c in batch]
        out["done"] = done
        ctx.update(output=out)
    left = len(candidates(conn))
    out["still_unbacked"] = left
    ctx.update(output=out)
    return "completed", (f"checked {len(done)} claims, relabelled {out.get('relabelled', 0)} sources; "
                         f"{left} claims still have no source that backs them")
