"""Claim flags: the owner says a claim is wrong, doubtful, out of date, or worth researching again.

A flag marks the claim wherever it is shown (lessons, Ask answers, Knowledge) until the owner resolves it.
A re-check job (kind 'recheck') reads the claim's sources again and looks for newer ones; its verdict
lands in the inbox, and the owner keeps, revises or withdraws the claim. Only the owner decides.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg

from intelligence.db import repo
from intelligence.services import GateError, inbox, knowledge

KINDS = {"wrong": "wrong", "doubtful": "doubtful", "outdated": "out of date", "research_again": "worth researching again"}
ACTIONS = ("keep", "revise", "withdraw", "dismiss")


def open_flag(conn: psycopg.Connection, claim_id: UUID | str) -> dict[str, Any] | None:
    return conn.execute("SELECT * FROM claim_flag WHERE claim_id = %s AND status <> 'resolved'",
                        (claim_id,)).fetchone()


def create(conn: psycopg.Connection, claim_id: UUID | str, kind: str, *, note: str = "", quote: str = "",
           topic_id: UUID | str | None = None, recheck: bool = True) -> dict[str, Any]:
    """Flag a claim (or update its open flag) and, unless told not to, start a re-check."""
    if kind not in KINDS:
        raise GateError(f"unknown flag kind: {kind}")
    claim = conn.execute("SELECT id, workspace_id FROM claim WHERE id = %s", (claim_id,)).fetchone()
    if not claim:
        raise GateError("claim not found")
    cur = knowledge.current_version(conn, claim_id)
    if cur is None or cur["status"] == "withdrawn":
        raise GateError("this claim is withdrawn already")
    flag = open_flag(conn, claim_id)
    if flag:
        flag = conn.execute(
            """UPDATE claim_flag SET kind = %s, note = CASE WHEN %s <> '' THEN %s ELSE note END,
                      quote = CASE WHEN %s <> '' THEN %s ELSE quote END, topic_id = coalesce(%s, topic_id)
               WHERE id = %s RETURNING *""",
            (kind, note, note, quote, quote, topic_id, flag["id"])).fetchone()
    else:
        flag = conn.execute(
            """INSERT INTO claim_flag (claim_id, workspace_id, kind, note, quote, topic_id)
               VALUES (%s,%s,%s,%s,%s,%s) RETURNING *""",
            (claim_id, claim["workspace_id"], kind, note.strip(), quote.strip()[:600], topic_id)).fetchone()
    repo.audit(conn, "owner", "claim.flagged", "claim", claim_id, kind=kind, flag_id=str(flag["id"]))
    if recheck and not _recheck_active(conn, flag):
        flag = start_recheck(conn, flag["id"])
    return view(conn, flag)


def _recheck_active(conn: psycopg.Connection, flag: dict[str, Any]) -> bool:
    if not flag["recheck_job_id"]:
        return False
    job = repo.get_job(conn, flag["recheck_job_id"])
    return bool(job and job["status"] in ("queued", "running", "paused", "cancel_requested"))


def start_recheck(conn: psycopg.Connection, flag_id: UUID | str) -> dict[str, Any]:
    flag = conn.execute("SELECT * FROM claim_flag WHERE id = %s", (flag_id,)).fetchone()
    if not flag or flag["status"] == "resolved":
        raise GateError("no open flag to re-check")
    cur = knowledge.current_version(conn, flag["claim_id"])
    jid = repo.enqueue_job(conn, flag["workspace_id"], f"Re-check: {cur['statement']}", kind="recheck",
                           title=f"Re-check: {cur['statement'][:100]}",
                           input={"flag_id": str(flag["id"]), "claim_id": str(flag["claim_id"])}, actor="owner")
    inbox.resolve(conn, "claim_flag", flag["id"])
    return conn.execute("UPDATE claim_flag SET status = 'checking', recheck_job_id = %s WHERE id = %s RETURNING *",
                        (jid, flag["id"])).fetchone()


def record_result(conn: psycopg.Connection, flag_id: UUID | str, result: dict[str, Any]) -> None:
    """Called by the re-check job: the verdict waits for the owner in the inbox."""
    flag = conn.execute("UPDATE claim_flag SET status = 'result_ready' WHERE id = %s AND status <> 'resolved' "
                        "RETURNING *", (flag_id,)).fetchone()
    if not flag:
        return
    cur = knowledge.current_version(conn, flag["claim_id"])
    inbox.add(conn, flag["workspace_id"], "claim_flag", "claim_flag", flag["id"],
              f"Re-check result: {cur['statement'][:110]}", claim_id=flag["claim_id"],
              verdict=result.get("verdict"), flag_kind=flag["kind"])


def resolve(conn: psycopg.Connection, flag_id: UUID | str, action: str, *, statement: str = "",
            note: str = "") -> dict[str, Any]:
    """The owner's decision: keep the claim as it is, revise it, withdraw it, or dismiss the flag."""
    if action not in ACTIONS:
        raise GateError(f"unknown action: {action}")
    flag = conn.execute("SELECT * FROM claim_flag WHERE id = %s", (flag_id,)).fetchone()
    if not flag or flag["status"] == "resolved":
        raise GateError("this flag is already settled")
    result = _result(conn, flag)
    why = note.strip() or (result or {}).get("note") or f"owner flagged it as {KINDS[flag['kind']]}"
    if action == "revise":
        text = statement.strip() or (result or {}).get("suggested_statement") or ""
        if not text:
            raise GateError("a revision needs the new statement")
        knowledge.revise_claim(conn, flag["claim_id"], statement=text, rationale=why)
    elif action == "withdraw":
        knowledge.revise_claim(conn, flag["claim_id"], statement="", rationale=why, withdraw=True)
    elif action == "keep":
        ws = flag["workspace_id"]
        conn.execute(
            """INSERT INTO change_decision (workspace_id, object_type, object_id, decision, summary, rationale,
                   decided_by) VALUES (%s,'claim',%s,'no_change',%s,%s,'owner')""",
            (ws, flag["claim_id"], "kept after a challenge", why))
    resolution = {"keep": "kept", "revise": "revised", "withdraw": "withdrawn", "dismiss": "dismissed"}[action]
    flag = conn.execute(
        """UPDATE claim_flag SET status = 'resolved', resolution = %s, resolution_note = %s, resolved_at = now()
           WHERE id = %s RETURNING *""", (resolution, note.strip() or None, flag_id)).fetchone()
    inbox.resolve(conn, "claim_flag", flag["id"])
    repo.audit(conn, "owner", f"claim.flag_{resolution}", "claim", flag["claim_id"], flag_id=str(flag["id"]))
    return view(conn, flag)


def _result(conn: psycopg.Connection, flag: dict[str, Any]) -> dict[str, Any] | None:
    if not flag["recheck_job_id"]:
        return None
    job = repo.get_job(conn, flag["recheck_job_id"])
    return (job or {}).get("output") or None


def view(conn: psycopg.Connection, flag: dict[str, Any]) -> dict[str, Any]:
    job = repo.get_job(conn, flag["recheck_job_id"]) if flag["recheck_job_id"] else None
    cur = knowledge.current_version(conn, flag["claim_id"])
    return {**flag, "label": KINDS[flag["kind"]], "statement": cur["statement"] if cur else None,
            "recheck": {"id": job["id"], "status": job["status"], "status_reason": job["status_reason"],
                        "output": job["output"], "created_at": job["created_at"],
                        "finished_at": job["finished_at"]} if job else None}


def for_claim(conn: psycopg.Connection, claim_id: UUID | str) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM claim_flag WHERE claim_id = %s ORDER BY created_at DESC",
                        (claim_id,)).fetchall()
    return [view(conn, r) for r in rows]


def list_flags(conn: psycopg.Connection, workspace_id: str | None = None,
               include_resolved: bool = False) -> list[dict[str, Any]]:
    rows = conn.execute(
        """SELECT * FROM claim_flag WHERE (%(ws)s::text IS NULL OR workspace_id = %(ws)s)
           AND (%(all)s OR status <> 'resolved') ORDER BY created_at DESC LIMIT 200""",
        {"ws": workspace_id, "all": include_resolved}).fetchall()
    return [view(conn, r) for r in rows]


def open_by_claim(conn: psycopg.Connection, claim_ids: list[str]) -> dict[str, dict[str, Any]]:
    """Open flags keyed by claim id, compact, for marking claims wherever they are shown."""
    if not claim_ids:
        return {}
    rows = conn.execute("SELECT id, claim_id, kind, status FROM claim_flag WHERE status <> 'resolved' "
                        "AND claim_id = ANY(%s::uuid[])", ([str(c) for c in claim_ids],)).fetchall()
    return {str(r["claim_id"]): {"id": r["id"], "kind": r["kind"], "status": r["status"],
                                 "label": KINDS[r["kind"]]} for r in rows}
