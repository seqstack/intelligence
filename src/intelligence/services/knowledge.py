"""Knowledge: from staged findings to versioned, evidence-linked claims (design §4).

* Accepting a finding creates a claim (or a new version of an existing claim) and
  copies its evidence links; nothing is overwritten. Earlier versions become
  'superseded' but stay queryable.
* Before auto-publishing, each finding is matched against the current claims: one
  that repeats a claim adds its evidence to it (corroborate), one that updates a
  claim becomes that claim's next version, and only the rest become new claims.
* Rejections and deferrals are kept with their rationale.
* A substantive claim change never edits a skill in place: dependent skills get a
  rewrite that goes through their test (automatic skills), or an impact review.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from intelligence.db.repo import audit, canonical_url
from intelligence.services import GateError, claim_text, inbox, sources, wiki

REVIEW_STATUSES = ("provisional", "reviewed")


# --------------------------------------------------------------------------- consolidation

def mark_duplicates(conn: psycopg.Connection, job_id: UUID, threshold: float = 0.6) -> int:
    """Flag near-identical findings within a job (trigram similarity). Keeps both; links the later one."""
    rows = conn.execute(
        """SELECT b.id AS dup, a.id AS keep FROM finding a JOIN finding b
             ON a.job_id = b.job_id AND a.id <> b.id
            AND (a.bundle_id, a.ordinal) < (b.bundle_id, b.ordinal)
           WHERE a.job_id = %s AND a.duplicate_of IS NULL AND b.duplicate_of IS NULL
             AND similarity(a.statement, b.statement) >= %s""",
        (job_id, threshold),
    ).fetchall()
    seen: set[UUID] = set()
    for r in rows:
        if r["dup"] in seen or r["keep"] in seen:
            continue
        conn.execute("UPDATE finding SET duplicate_of = %s WHERE id = %s", (r["keep"], r["dup"]))
        seen.add(r["dup"])
    return len(seen)


# --------------------------------------------------------------------------- finding review

def _finding(conn: psycopg.Connection, finding_id: UUID) -> dict[str, Any]:
    f = conn.execute("SELECT * FROM finding WHERE id = %s", (finding_id,)).fetchone()
    if f is None:
        raise GateError("finding not found")
    return f


def accept_finding(conn: psycopg.Connection, finding_id: UUID, *, reviewer: str = "owner",
                   status: str = "reviewed", claim_id: UUID | None = None, statement: str | None = None,
                   note: str = "") -> dict[str, Any]:
    if status not in REVIEW_STATUSES:
        raise GateError("status must be provisional or reviewed")
    f = _finding(conn, finding_id)
    if f["review_status"] == "accepted":
        raise GateError("finding already accepted")
    evidence = conn.execute("SELECT * FROM finding_evidence WHERE finding_id = %s", (finding_id,)).fetchall()
    if not evidence:
        raise GateError("a claim needs at least one evidence link; this finding has none")
    text = (statement or "").strip() or (f["verification"] or {}).get("corrected_statement") or f["statement"]
    with conn.transaction():
        if claim_id is None:
            claim_id = conn.execute("INSERT INTO claim (workspace_id) VALUES (%s) RETURNING id",
                                    (f["workspace_id"],)).fetchone()["id"]
            prev = None
        else:
            prev = current_version(conn, claim_id)
            if prev is None:
                raise GateError("claim not found")
        cv = _insert_version(conn, claim_id, (prev["version"] if prev else 0) + 1, text, status,
                             scope=f["scope"], limitations=f["limitations"], confidence=f["confidence"],
                             finding_id=finding_id, change_note=note or ("revision from finding" if prev else ""))
        for e in evidence:
            conn.execute(
                """INSERT INTO evidence_link (claim_version_id, source_id, locator, relation, excerpt)
                   VALUES (%s,%s,%s,%s,%s)""",
                (cv, e["source_id"], e["locator"], e["relation"], e["excerpt"]),
            )
        if prev:
            _copy_evidence(conn, prev["id"], cv, as_context=True)
            conn.execute("UPDATE claim_version SET status = 'superseded' WHERE id = %s", (prev["id"],))
        conn.execute("UPDATE finding SET review_status = 'accepted', review_note = %s, claim_version_id = %s "
                     "WHERE id = %s", (note, cv, finding_id))
        _review(conn, f["workspace_id"], "finding", finding_id, "approve", note, reviewer)
        conn.execute(
            """INSERT INTO change_decision (workspace_id, object_type, object_id, from_version_id, to_version_id,
                   decision, summary, rationale, evidence, decided_by)
               VALUES (%s,'claim',%s,%s,%s,%s,%s,%s,%s,%s)""",
            (f["workspace_id"], claim_id, prev["id"] if prev else None, cv,
             "adopted" if prev else "created", text[:200], note, Jsonb({"findings": [str(finding_id)]}),
             reviewer),
        )
        audit(conn, reviewer, "claim.published", "claim", claim_id, version_id=str(cv), status=status)
    if prev:
        flag_impact(conn, claim_id, f"claim revised: {text[:120]}")
    wiki.on_claim_changed(conn, f["workspace_id"], claim_id, "claim revised" if prev else "new claim")
    _maybe_close_findings_item(conn, f["job_id"])
    return {"claim_id": claim_id, "claim_version_id": cv}


def reject_finding(conn: psycopg.Connection, finding_id: UUID, *, reviewer: str = "owner", note: str = "",
                   decision: str = "rejected") -> None:
    if decision not in ("rejected", "deferred"):
        raise GateError("decision must be rejected or deferred")
    f = _finding(conn, finding_id)
    conn.execute("UPDATE finding SET review_status = %s, review_note = %s WHERE id = %s",
                 (decision, note, finding_id))
    _review(conn, f["workspace_id"], "finding", finding_id, "reject" if decision == "rejected" else "defer",
            note, reviewer)
    audit(conn, reviewer, f"finding.{decision}", "finding", finding_id, note=note)
    _maybe_close_findings_item(conn, f["job_id"])


def save_verdict(conn: psycopg.Connection, ws: str, check_id: UUID, v: dict[str, Any]) -> None:
    """One verdict from the independent check, kept the moment it is given."""
    with conn.transaction():
        conn.execute("UPDATE finding SET verification = %s WHERE id = %s",
                     (Jsonb({**v, "job_id": str(check_id), "at": datetime.now(UTC).isoformat()}), v["finding_id"]))
        for st in v.get("source_types") or []:
            conn.execute("UPDATE source SET source_type = %s WHERE workspace_id = %s AND canonical_url = %s "
                         "AND source_type = 'unclassified'", (st["source_type"], ws, canonical_url(st["url"])))
            sources.set_title(conn, ws, st["url"], st.get("title"))
            if st.get("relation") in RELATIONS:  # the verifier read the source; its reading wins over the researcher's
                conn.execute(
                    """UPDATE finding_evidence e SET relation = %s FROM source s
                       WHERE e.finding_id = %s AND s.id = e.source_id AND s.canonical_url = %s""",
                    (st["relation"], v["finding_id"], canonical_url(st["url"])))


def check_ended(conn: psycopg.Connection, job_id: UUID | str | None, how: str) -> None:
    """The check ended early (``how``: stopped or failed). Hand the run to the owner instead of leaving it
    'verifying' for ever; the verdicts given so far are kept and nothing is published."""
    j = conn.execute("SELECT * FROM research_job WHERE id = %s", (job_id,)).fetchone() if job_id else None
    if not j or j["status"] != "verifying":
        return
    n = conn.execute("SELECT count(*) AS n, count(verification) AS done FROM finding WHERE job_id = %s "
                     "AND duplicate_of IS NULL", (job_id,)).fetchone()
    conn.execute("UPDATE research_job SET status = 'review_ready', finished_at = now(), status_reason = %s WHERE id = %s",
                 (f"the check {'was stopped' if how == 'stopped' else 'failed'} after {n['done']} of {n['n']} findings", job_id))
    inbox.add(conn, j["workspace_id"], "findings", "research_job", job_id, f"Review findings: {j['title'][:100]}")


RELATIONS = ("supports", "challenges", "context")
VERIFIER = "verifier"
PUBLISHED_VERDICTS = ("supported", "partially_supported")
ACTIVE = ("provisional", "reviewed")


def publish_text(v: dict[str, Any], statement: str = "") -> tuple[str | None, str]:
    """(wording to publish instead of the finding's own, or None; reason it is not published, or "").

    The wording is the verifier's narrower one for a partially supported finding, else its restatement of a
    statement framed around its source. A note about the research is never published."""
    verdict = v.get("verdict") or "unknown"
    corrected = (v.get("corrected_statement") or "").strip()
    restated = (v.get("restated") or "").strip()
    if verdict == "partially_supported" and not corrected:
        return None, "partially supported, but the verifier gave no narrower wording"
    if verdict not in PUBLISHED_VERDICTS:
        return None, verdict.replace("_", " ")
    text = corrected or restated or None
    note = claim_text.process_note(text or statement)
    if note:
        return None, note
    return text, ""


# A source that couldn't be read is checked again later instead of rejected, this many times, this far apart.
SOURCE_RETRIES = 3
SOURCE_RETRY_AFTER = timedelta(days=1)


def defer_unreadable(conn: psycopg.Connection, finding: dict[str, Any], v: dict[str, Any]) -> bool:
    """Set a finding whose source couldn't be read aside for a later check. False once it has had its retries."""
    tries = conn.execute("SELECT source_retries FROM finding WHERE id = %s", (finding["id"],)).fetchone()["source_retries"]
    if tries >= SOURCE_RETRIES:
        return False
    conn.execute("UPDATE finding SET review_status = 'deferred', review_note = %s, source_retries = source_retries + 1 "
                 "WHERE id = %s",
                 (f"source could not be read; checked again later (try {tries + 1} of {SOURCE_RETRIES})", finding["id"]))
    return True


def schedule_source_retry(conn: psycopg.Connection, job_id: UUID) -> UUID | None:
    """One later verification of a run's deferred findings (a queued one absorbs further deferrals)."""
    from intelligence.db import repo
    j = conn.execute("SELECT workspace_id, title FROM research_job WHERE id = %s", (job_id,)).fetchone()
    busy = conn.execute("SELECT id FROM research_job WHERE kind = 'verification' AND status IN ('queued','paused') "
                        "AND input->>'parent_job_id' = %s AND (input->>'retry')::boolean", (str(job_id),)).fetchone()
    if busy:
        return busy["id"]
    jid = repo.enqueue_job(conn, j["workspace_id"], f"Check again the sources that couldn't be read: {j['title']}",
                           kind="verification", parent_job_id=job_id, actor="system",
                           title=f"Check again: {j['title'][:100]}", input={"parent_job_id": str(job_id), "retry": True})
    conn.execute("UPDATE research_job SET run_after = %s WHERE id = %s", (datetime.now(UTC) + SOURCE_RETRY_AFTER, jid))
    return jid


def reopen_deferred(conn: psycopg.Connection, job_id: UUID) -> int:
    """Before a retry: the run's findings set aside for an unreadable source go back to be checked."""
    return conn.execute(
        """UPDATE finding SET review_status = 'staged', review_note = '', verification = NULL
           WHERE job_id = %s AND review_status = 'deferred' AND source_retries > 0""", (job_id,)).rowcount


# --------------------------------------------------------------------------- matching to existing claims

_STOP = frozenset("""the and for are was were with that this from have has had not but can its than into more most
such also which when their they them been being only other some these those over between about after before each
all any may per use used using will would should could does did how what who why where there here then while""".split())


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) >= 3 and w not in _STOP}


def claim_candidates(conn: psycopg.Connection, ws: str, statement: str, limit: int = 5) -> list[dict[str, Any]]:
    """Current claims of the workspace most like ``statement``: the ones a new finding might repeat or update.
    Ranked by shared words and trigram similarity; a candidate shares at least two significant words."""
    words = _words(statement)
    if not words:
        return []
    rows = conn.execute(
        """WITH cur AS (SELECT DISTINCT ON (cv.claim_id) cv.claim_id, cv.id AS version_id, cv.statement, cv.status,
                               cv.tsv, cv.recorded_at
                        FROM claim_version cv JOIN claim c ON c.id = cv.claim_id WHERE c.workspace_id = %(ws)s
                        ORDER BY cv.claim_id, cv.version DESC)
           SELECT claim_id, version_id, statement, recorded_at,
                  similarity(statement, %(s)s) + ts_rank(tsv, to_tsquery('simple', %(q)s)) AS score
           FROM cur WHERE status IN ('provisional', 'reviewed')
             AND (tsv @@ to_tsquery('simple', %(q)s) OR statement %% %(s)s)
           ORDER BY score DESC LIMIT %(n)s""",
        {"ws": ws, "s": statement, "q": " | ".join(sorted(words)), "n": limit * 3}).fetchall()
    return [r for r in rows if len(words & _words(r["statement"])) >= 2][:limit]


def publishable_findings(conn: psycopg.Connection, job_id: UUID) -> list[dict[str, Any]]:
    """Staged findings of a run that auto-publish would publish and that are not yet matched to the claims."""
    rows = conn.execute(
        """SELECT f.id, f.statement, f.verification FROM finding f WHERE f.job_id = %s AND f.review_status = 'staged'
           AND f.duplicate_of IS NULL AND f.verification IS NOT NULL AND NOT f.verification ? 'match'
           AND EXISTS (SELECT 1 FROM finding_evidence e WHERE e.finding_id = f.id)
           ORDER BY f.bundle_id, f.ordinal""", (job_id,)).fetchall()
    out = []
    for r in rows:
        corrected, reason = publish_text(r["verification"], r["statement"])
        if not reason:
            out.append({"id": r["id"], "text": corrected or r["statement"]})
    return out


def record_match(conn: psycopg.Connection, finding_id: UUID, match: dict[str, Any]) -> None:
    """Keep how a finding relates to the existing claims next to its verdict, where the owner can see it."""
    conn.execute("UPDATE finding SET verification = coalesce(verification, '{}'::jsonb) || jsonb_build_object("
                 "'match', %s::jsonb) WHERE id = %s", (Jsonb(match), finding_id))


def _active_claim(conn: psycopg.Connection, claim_id: Any, ws: str) -> dict[str, Any] | None:
    cur = conn.execute(
        """SELECT cv.* FROM claim_version cv JOIN claim c ON c.id = cv.claim_id
           WHERE cv.claim_id = %s AND c.workspace_id = %s ORDER BY cv.version DESC LIMIT 1""",
        (claim_id, ws)).fetchone()
    return cur if cur and cur["status"] in ACTIVE else None


def corroborate(conn: psycopg.Connection, finding_id: UUID, claim_id: UUID, *, reviewer: str = "owner",
                note: str = "") -> dict[str, Any]:
    """The finding says what a current claim already says: add its evidence to that claim instead of publishing
    a second claim. The statement does not change, so no lesson needs rewriting."""
    f = _finding(conn, finding_id)
    if f["review_status"] == "accepted":
        raise GateError("finding already accepted")
    cur = _active_claim(conn, claim_id, f["workspace_id"])
    if cur is None:
        raise GateError("the claim is no longer current")
    evidence = conn.execute("SELECT * FROM finding_evidence WHERE finding_id = %s", (finding_id,)).fetchall()
    if not evidence:
        raise GateError("a claim needs at least one evidence link; this finding has none")
    with conn.transaction():
        added = 0
        for e in evidence:
            added += conn.execute(
                """INSERT INTO evidence_link (claim_version_id, source_id, locator, relation, excerpt)
                   SELECT %s,%s,%s,%s,%s WHERE NOT EXISTS (SELECT 1 FROM evidence_link x WHERE x.claim_version_id = %s
                       AND x.source_id = %s AND x.locator = %s)""",
                (cur["id"], e["source_id"], e["locator"], e["relation"], e["excerpt"], cur["id"], e["source_id"],
                 e["locator"])).rowcount
        conn.execute("UPDATE finding SET review_status = 'accepted', review_note = %s, claim_version_id = %s "
                     "WHERE id = %s", (note, cur["id"], finding_id))
        _review(conn, f["workspace_id"], "finding", finding_id, "approve", note, reviewer)
        conn.execute(
            """INSERT INTO change_decision (workspace_id, object_type, object_id, from_version_id, to_version_id,
                   decision, summary, rationale, evidence, decided_by)
               VALUES (%s,'claim',%s,%s,%s,'no_change',%s,%s,%s,%s)""",
            (f["workspace_id"], claim_id, cur["id"], cur["id"], f"corroborated: {cur['statement'][:180]}", note,
             Jsonb({"findings": [str(finding_id)]}), reviewer))
        audit(conn, reviewer, "claim.corroborated", "claim", claim_id, version_id=str(cur["id"]), evidence_added=added)
    _maybe_close_findings_item(conn, f["job_id"])
    return {"claim_id": claim_id, "claim_version_id": cur["id"], "evidence_added": added}


def auto_publish_enabled(conn: psycopg.Connection, ws: str) -> bool:
    row = conn.execute("SELECT config FROM workspace WHERE id = %s", (ws,)).fetchone()
    return bool(row) and (row["config"] or {}).get("auto_publish", True) is not False


def auto_publish(conn: psycopg.Connection, job_id: UUID) -> dict[str, Any]:
    """Let the verification verdict decide instead of the owner.

    supported -> published as written; partially_supported -> published in the verifier's narrower wording;
    anything else (or no evidence, or no narrower wording) -> not published, with the verdict as the reason.
    Findings without a verdict stay staged for the owner. Every decision is recorded with reviewer 'verifier'.
    """
    rows = conn.execute(
        """SELECT id, statement, verification FROM finding WHERE job_id = %s AND review_status = 'staged'
           AND duplicate_of IS NULL AND verification IS NOT NULL ORDER BY bundle_id, ordinal""", (job_id,)).fetchall()
    published, held, revised, corroborated, deferred = [], [], [], [], []
    ws = _job_ws(conn, job_id)
    for f in rows:
        v = f["verification"] or {}
        verdict = v.get("verdict") or "unknown"
        corrected, reason = publish_text(v, f["statement"])
        if not reason and not _backed(conn, f["id"], v):
            reason = "the verifier found no cited source that backs it"
        if verdict == "source_unavailable" and defer_unreadable(conn, f, v):
            deferred.append(str(f["id"]))
            continue
        if not reason:
            note = f"published automatically: verifier found it {verdict.replace('_', ' ')}"
            m = v.get("match") or {}
            target = m.get("claim_id") if m.get("relation") in ("same", "updates") else None
            if target and str(target) in revised:  # one update per claim per run; later ones stand alone
                target = None
            if target and _active_claim(conn, target, ws) is None:
                target = None
            try:
                if target and m["relation"] == "same":
                    corroborate(conn, f["id"], target, reviewer=VERIFIER,
                                note=f"{note}; it repeats an existing claim, so its evidence was added there")
                    corroborated.append(str(target))
                else:
                    accept_finding(conn, f["id"], reviewer=VERIFIER, statement=corrected, claim_id=target,
                                   note=f"{note}; it updates an existing claim: {m.get('reason', '')}".rstrip(": ")
                                   if target else note)
                    if target:
                        revised.append(str(target))
                published.append(str(f["id"]))
                continue
            except GateError as e:
                reason = str(e)
        note = f"not published: {reason}" + (f" ({v['note'][:300]})" if v.get("note") else "")
        reject_finding(conn, f["id"], reviewer=VERIFIER, note=note)
        held.append({"finding_id": str(f["id"]), "statement": f["statement"][:300], "reason": reason})
    if held and len(published) == len(corroborated) and wiki.auto_enabled(conn, ws):
        # Nothing changed the claims, but unconfirmed statements are hints for new gaps.
        wiki.schedule_organize(conn, ws, reason="unverified findings")
    if deferred:
        schedule_source_retry(conn, job_id)
    left = conn.execute("SELECT count(*) n FROM finding WHERE job_id = %s AND review_status = 'staged' "
                        "AND duplicate_of IS NULL", (job_id,)).fetchone()["n"]
    return {"published": len(published), "not_published": len(held), "left_for_owner": left, "held": held,
            "revised": len(revised), "corroborated": len(corroborated), "deferred": len(deferred)}


def _backed(conn: psycopg.Connection, finding_id: UUID, v: dict[str, Any]) -> bool:
    """A source backs the finding. Only the verifier's own labels count: verdicts from before it gave them pass."""
    if not any(st.get("relation") for st in v.get("source_types") or []):
        return True
    return conn.execute("SELECT EXISTS (SELECT 1 FROM finding_evidence WHERE finding_id = %s "
                        "AND relation = 'supports') AS ok", (finding_id,)).fetchone()["ok"]


def _job_ws(conn: psycopg.Connection, job_id: UUID) -> str:
    return conn.execute("SELECT workspace_id FROM research_job WHERE id = %s", (job_id,)).fetchone()["workspace_id"]


def _maybe_close_findings_item(conn: psycopg.Connection, job_id: UUID) -> None:
    left = conn.execute("SELECT count(*) n FROM finding WHERE job_id = %s AND review_status = 'staged' "
                        "AND duplicate_of IS NULL", (job_id,)).fetchone()["n"]
    if left == 0:
        inbox.resolve(conn, "findings", job_id)


# --------------------------------------------------------------------------- claims

def current_version(conn: psycopg.Connection, claim_id: UUID) -> dict[str, Any] | None:
    return conn.execute("SELECT * FROM claim_version WHERE claim_id = %s ORDER BY version DESC LIMIT 1",
                        (claim_id,)).fetchone()


def _insert_version(conn, claim_id, version, statement, status, *, scope=None, limitations=None,
                    confidence=None, finding_id=None, change_note="") -> UUID:
    return conn.execute(
        """INSERT INTO claim_version (claim_id, version, statement, scope, limitations, confidence, status,
               derived_from_finding_id, change_note)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
        (claim_id, version, statement, Jsonb(scope or {}), limitations or [], confidence, status, finding_id,
         change_note),
    ).fetchone()["id"]


def _copy_evidence(conn, from_cv: UUID, to_cv: UUID, *, as_context: bool = False) -> None:
    """Carry the previous version's sources over. ``as_context``: the new wording came from a finding with its own
    verified sources, so the old ones (checked only against the old wording) are kept as context, not support."""
    conn.execute(
        f"""INSERT INTO evidence_link (claim_version_id, source_id, locator, relation, excerpt)
           SELECT %s, source_id, locator, {"CASE WHEN relation = 'supports' THEN 'context' ELSE relation END"
                                          if as_context else "relation"}, excerpt FROM evidence_link e
           WHERE claim_version_id = %s AND NOT EXISTS (
               SELECT 1 FROM evidence_link x WHERE x.claim_version_id = %s AND x.source_id = e.source_id
                 AND x.locator = e.locator)""",
        (to_cv, from_cv, to_cv),
    )


def revise_claim(conn: psycopg.Connection, claim_id: UUID, *, statement: str, rationale: str,
                 status: str = "reviewed", limitations: list[str] | None = None, reviewer: str = "owner",
                 withdraw: bool = False) -> UUID:
    prev = current_version(conn, claim_id)
    if prev is None:
        raise GateError("claim not found")
    if not rationale.strip():
        raise GateError("a revision needs a rationale")
    new_status = "withdrawn" if withdraw else status
    ws = conn.execute("SELECT workspace_id FROM claim WHERE id = %s", (claim_id,)).fetchone()["workspace_id"]
    with conn.transaction():
        cv = _insert_version(conn, claim_id, prev["version"] + 1, statement or prev["statement"], new_status,
                             scope=prev["scope"], limitations=limitations if limitations is not None
                             else prev["limitations"], confidence=prev["confidence"], change_note=rationale)
        _copy_evidence(conn, prev["id"], cv)
        conn.execute("UPDATE claim_version SET status = 'superseded' WHERE id = %s", (prev["id"],))
        conn.execute(
            """INSERT INTO change_decision (workspace_id, object_type, object_id, from_version_id, to_version_id,
                   decision, summary, rationale, decided_by) VALUES (%s,'claim',%s,%s,%s,%s,%s,%s,%s)""",
            (ws, claim_id, prev["id"], cv, "withdrawn" if withdraw else "adopted",
             ("withdrawn: " if withdraw else "") + (statement or prev["statement"])[:200], rationale, reviewer),
        )
        _review(conn, ws, "claim", claim_id, "approve" if not withdraw else "reject", rationale, reviewer)
        audit(conn, reviewer, "claim.withdrawn" if withdraw else "claim.revised", "claim", claim_id)
    flag_impact(conn, claim_id, ("claim withdrawn: " if withdraw else "claim revised: ") + rationale[:120],
                withdrawn=withdraw)
    wiki.on_claim_changed(conn, ws, claim_id, "claim withdrawn" if withdraw else "claim revised")
    return cv


def flag_impact(conn: psycopg.Connection, claim_id: UUID, reason: str, *, withdrawn: bool = False) -> int:
    """Skills in use that depend on this claim: rewritten from the current claims (automatic skills), or marked
    for the owner's impact review (automatic skills off)."""
    from intelligence.services import library
    return len(library.on_claim_changed(conn, claim_id, reason, withdrawn=withdrawn))


def get_claim(conn: psycopg.Connection, claim_id: UUID) -> dict[str, Any] | None:
    claim = conn.execute("SELECT * FROM claim WHERE id = %s", (claim_id,)).fetchone()
    if claim is None:
        return None
    versions = conn.execute(
        "SELECT id, version, statement, status, confidence, limitations, change_note, recorded_at, "
        "derived_from_finding_id FROM claim_version WHERE claim_id = %s ORDER BY version DESC", (claim_id,)
    ).fetchall()
    for v in versions:
        v["evidence"] = conn.execute(
            """SELECT e.locator, e.relation, e.excerpt, s.url, s.domain, s.source_type, s.id AS source_id
               FROM evidence_link e JOIN source s ON s.id = e.source_id WHERE e.claim_version_id = %s""",
            (v["id"],),
        ).fetchall()
    dependents = conn.execute(
        """SELECT DISTINCT s.id, s.name, sv.version, sv.id AS version_id, (s.active_version_id = sv.id) AS active
           FROM skill_dependency d JOIN skill_version sv ON sv.id = d.skill_version_id
           JOIN skill s ON s.id = sv.skill_id JOIN claim_version cv ON cv.id = d.claim_version_id
           WHERE cv.claim_id = %s""", (claim_id,)).fetchall()
    decisions = conn.execute("SELECT * FROM change_decision WHERE object_id = %s ORDER BY decided_at DESC",
                             (claim_id,)).fetchall()
    return {**claim, "versions": versions, "dependents": dependents, "decisions": decisions}


def list_claims(conn: psycopg.Connection, workspace_id: str, q: str | None = None,
                include_inactive: bool = False) -> list[dict[str, Any]]:
    return conn.execute(
        """WITH cur AS (SELECT DISTINCT ON (cv.claim_id) cv.* FROM claim_version cv JOIN claim c ON c.id = cv.claim_id
                        WHERE c.workspace_id = %(ws)s ORDER BY cv.claim_id, cv.version DESC)
           SELECT cur.claim_id AS id, cur.id AS version_id, cur.version, cur.statement, cur.status, cur.confidence,
                  cur.recorded_at,
                  (SELECT count(*) FROM evidence_link e WHERE e.claim_version_id = cur.id) AS evidence_count,
                  (SELECT count(*) FROM evidence_link e WHERE e.claim_version_id = cur.id
                      AND e.relation = 'challenges') AS challenges
           FROM cur
           WHERE (%(all)s OR cur.status IN ('provisional', 'reviewed'))
             AND (%(q)s::text IS NULL OR cur.tsv @@ plainto_tsquery('simple', %(q)s) OR cur.statement %% %(q)s
                  OR cur.statement ILIKE '%%' || %(q)s || '%%')
           ORDER BY cur.recorded_at DESC LIMIT 300""",
        {"ws": workspace_id, "q": q or None, "all": include_inactive},
    ).fetchall()


# --------------------------------------------------------------------------- seed context consent

def decide_consent(conn: psycopg.Connection, context_id: UUID, grant: bool, reviewer: str = "owner") -> None:
    """Granting imports user-reported context as a memory (provenance user_reported), never as evidence."""
    ctx = conn.execute("SELECT * FROM seed_context WHERE id = %s", (context_id,)).fetchone()
    if ctx is None:
        raise GateError("context not found")
    if ctx["consent"] != "pending":
        raise GateError(f"consent already {ctx['consent']}")
    with conn.transaction():
        conn.execute("UPDATE seed_context SET consent = %s, consent_at = now() WHERE id = %s",
                     ("granted" if grant else "declined", context_id))
        if grant:
            conn.execute(
                """INSERT INTO experience_memory (workspace_id, title, observation, provenance, source_ref, context)
                   VALUES (%s,%s,%s,'user_reported',%s,%s)""",
                (ctx["workspace_id"], f"Historical context ({ctx['seed_key']})", ctx["text"],
                 f"seed_context:{context_id}", Jsonb({"note": "User-reported; not a verified finding."})),
            )
        audit(conn, reviewer, "seed_context.granted" if grant else "seed_context.declined", "seed_context",
              context_id)
    inbox.resolve(conn, "consent", context_id)


def _review(conn, workspace_id, object_type, object_id, decision, rationale, reviewer, candidate_hash=None):
    conn.execute(
        """INSERT INTO review (workspace_id, object_type, object_id, decision, rationale, reviewer, candidate_hash)
           VALUES (%s,%s,%s,%s,%s,%s,%s)""",
        (workspace_id, object_type, object_id, decision, rationale, reviewer, candidate_hash),
    )
