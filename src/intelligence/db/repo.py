"""Repository functions. Every function takes an open connection."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from intelligence.runtime.events import RuntimeEvent
from intelligence.runtime.ratelimit import Decision, Snapshot

TRACKING_PARAMS = ("utm_", "gclid", "fbclid", "mc_cid", "mc_eid")


# --------------------------------------------------------------------------- utilities

def canonical_url(url: str) -> str:
    """Lower-case scheme/host, drop fragment, tracking params and trailing slash."""
    parts = urlsplit(url.strip())
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
             if not k.lower().startswith(TRACKING_PARAMS)]
    path = parts.path.rstrip("/") or "/"
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, urlencode(query), ""))


def bundle_key(bundle: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(bundle, sort_keys=True).encode()).hexdigest()[:24]


def _ts(epoch: float | int | None) -> datetime | None:
    return datetime.fromtimestamp(epoch, UTC) if epoch else None


def audit(conn: psycopg.Connection, actor: str, action: str, object_type: str, object_id: Any,
          **details: Any) -> None:
    conn.execute(
        "INSERT INTO audit_event (actor, action, object_type, object_id, details) VALUES (%s,%s,%s,%s,%s)",
        (actor, action, object_type, str(object_id), Jsonb(details)),
    )


# --------------------------------------------------------------------------- workspaces & seeds

CONSENT_INBOX = """INSERT INTO inbox_item (workspace_id, kind, object_type, object_id, title, detail)
    SELECT sc.workspace_id, 'consent', 'seed_context', sc.id,
           'Use your earlier notes in ' || w.name || '?', '{}'::jsonb
    FROM seed_context sc JOIN workspace w ON w.id = sc.workspace_id WHERE sc.workspace_id = %(ws)s AND sc.consent = 'pending'
      AND NOT EXISTS (SELECT 1 FROM inbox_item i WHERE i.kind = 'consent' AND i.object_id = sc.id)"""


def seed_workspace(conn: psycopg.Connection, seed: dict[str, Any], version: int) -> dict[str, Any]:
    """Create a seeded workspace if absent. Never overwrites an existing one."""
    with conn.transaction():
        row = conn.execute(
            """INSERT INTO workspace (id, name, kind, description, config, seed_id, seed_version)
               VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (id) DO NOTHING RETURNING id""",
            (seed["id"], seed["name"], seed["kind"], seed["description"], Jsonb(seed["config"]),
             seed["id"], version),
        ).fetchone()
        contexts = 0
        for key, text in seed.get("historical_context", {}).items():
            cur = conn.execute(
                """INSERT INTO seed_context (workspace_id, seed_key, text) VALUES (%s,%s,%s)
                   ON CONFLICT (workspace_id, seed_key) DO NOTHING""",
                (seed["id"], key, text),
            )
            contexts += cur.rowcount
        # A pending consent is a decision: surface it with the other decisions, not only on the Memory page.
        conn.execute(CONSENT_INBOX, {"ws": seed["id"]})
        if row:
            audit(conn, "system", "workspace.seeded", "workspace", seed["id"], version=version)
    return {"workspace": seed["id"], "created": bool(row), "contexts_added": contexts}


def get_workspace(conn: psycopg.Connection, workspace_id: str) -> dict[str, Any] | None:
    return conn.execute("SELECT * FROM workspace WHERE id = %s", (workspace_id,)).fetchone()


# --------------------------------------------------------------------------- job queue

def clip(text: str, limit: int) -> str:
    """Shorten text to at most `limit` characters at a word boundary, marking the cut with an ellipsis."""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    cut = text[: limit - 1].rsplit(" ", 1)[0].rstrip(",;:.-")
    return cut + "…"


def enqueue_job(conn: psycopg.Connection, workspace_id: str, prompt: str, *, mode: str | None = "auto",
                title: str | None = None, parent_job_id: UUID | None = None, kind: str = "research",
                input: dict[str, Any] | None = None, actor: str = "user") -> UUID:
    if kind not in ("research", "maintenance"):
        mode = None
    row = conn.execute(
        """INSERT INTO research_job (workspace_id, prompt, mode, title, parent_job_id, kind, input)
           VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
        (workspace_id, prompt, mode, title or clip((prompt.strip().splitlines() or [kind])[0], 120), parent_job_id,
         kind, Jsonb(json.loads(json.dumps(input or {}, default=str)))),
    ).fetchone()
    audit(conn, actor, "job.enqueued", "research_job", row["id"], kind=kind, mode=mode)
    return row["id"]


def claim_next_job(conn: psycopg.Connection, worker_id: str) -> dict[str, Any] | None:
    """Atomically take the oldest runnable queued job (SKIP LOCKED: safe with many workers)."""
    return conn.execute(
        """UPDATE research_job SET status = 'running', status_reason = NULL, attempts = attempts + 1,
                  locked_by = %s, locked_at = now(), heartbeat_at = now(),
                  started_at = coalesce(started_at, now())
           WHERE id = (SELECT id FROM research_job
                       WHERE status = 'queued' AND run_after <= now()
                       ORDER BY run_after, created_at
                       FOR UPDATE SKIP LOCKED LIMIT 1)
           RETURNING *""",
        (worker_id,),
    ).fetchone()


def recover_stale_jobs(conn: psycopg.Connection, stale_after_s: int = 300) -> int:
    """Requeue jobs whose worker stopped heartbeating (crash recovery)."""
    cur = conn.execute(
        """UPDATE research_job SET status = 'queued', locked_by = NULL,
                  status_reason = 'recovered after worker heartbeat was lost'
           WHERE status IN ('running', 'cancel_requested')
             AND heartbeat_at < now() - make_interval(secs => %s)""",
        (stale_after_s,),
    )
    return cur.rowcount


def release_worker_jobs(conn: psycopg.Connection, worker_id: str) -> int:
    """A worker that is stopping hands its jobs back: running ones wait in the queue again (the try is not
    counted) and ones being stopped end as cancelled."""
    cur = conn.execute(
        """UPDATE research_job SET locked_by = NULL,
                  status = CASE WHEN status = 'cancel_requested' THEN 'cancelled' ELSE 'queued' END,
                  attempts = CASE WHEN status = 'cancel_requested' THEN attempts ELSE greatest(attempts - 1, 0) END,
                  finished_at = CASE WHEN status = 'cancel_requested' THEN now() ELSE finished_at END,
                  status_reason = CASE WHEN status = 'cancel_requested' THEN 'cancelled by user'
                                       ELSE 'queued again: the worker was stopped' END
           WHERE locked_by = %s AND status IN ('running', 'cancel_requested')""", (worker_id,))
    return cur.rowcount


def heartbeat(conn: psycopg.Connection, job_id: UUID) -> str:
    row = conn.execute(
        "UPDATE research_job SET heartbeat_at = now() WHERE id = %s RETURNING status", (job_id,)
    ).fetchone()
    return row["status"] if row else "missing"


def update_job(conn: psycopg.Connection, job_id: UUID, **fields: Any) -> None:
    if not fields:
        return
    cols = ", ".join(f"{k} = %s" for k in fields)
    vals = [Jsonb(json.loads(json.dumps(v, default=str))) if isinstance(v, (dict, list)) else v
            for v in fields.values()]
    conn.execute(f"UPDATE research_job SET {cols} WHERE id = %s", (*vals, job_id))


def request_cancel(conn: psycopg.Connection, job_id: UUID) -> str:
    row = conn.execute(
        """UPDATE research_job
           SET status = CASE WHEN status = 'running' THEN 'cancel_requested' ELSE 'cancelled' END,
               finished_at = CASE WHEN status = 'running' THEN finished_at ELSE now() END
           WHERE id = %s AND status IN ('queued', 'paused', 'running', 'draft') RETURNING status, kind, input""",
        (job_id,),
    ).fetchone()
    if row:
        audit(conn, "user", "job.cancel_requested", "research_job", job_id)
        if row["kind"] == "verification" and row["status"] == "cancelled":  # never reached a worker
            from intelligence.services import knowledge
            knowledge.check_ended(conn, (row["input"] or {}).get("parent_job_id"), "stopped")
    return row["status"] if row else "not cancellable"


def get_job(conn: psycopg.Connection, job_id: UUID | str) -> dict[str, Any] | None:
    return conn.execute("SELECT * FROM research_job WHERE id = %s", (job_id,)).fetchone()


# --------------------------------------------------------------------------- events & tasks

def insert_event(conn: psycopg.Connection, job_id: UUID, ev: RuntimeEvent) -> None:
    conn.execute(
        "INSERT INTO job_event (job_id, seq, ts, type, agent, data) VALUES (%s,%s,%s,%s,%s,%s)"
        " ON CONFLICT (job_id, seq) DO NOTHING",
        (job_id, ev.seq, _ts(ev.ts), ev.type, ev.agent, Jsonb(json.loads(json.dumps(ev.data, default=str)))),
    )


def task_started(conn: psycopg.Connection, job_id: UUID, ev: RuntimeEvent) -> None:
    conn.execute(
        """INSERT INTO agent_task (job_id, tool_use_id, task_id, description, subagent_type)
           VALUES (%s,%s,%s,%s,%s)
           ON CONFLICT (job_id, tool_use_id) DO UPDATE SET task_id = EXCLUDED.task_id""",
        (job_id, ev.agent, ev.data.get("task_id"), ev.data.get("description"), ev.data.get("task_type")),
    )


def agent_spawned(conn: psycopg.Connection, job_id: UUID, ev: RuntimeEvent) -> None:
    conn.execute(
        """INSERT INTO agent_task (job_id, tool_use_id, subagent_type, description) VALUES (%s,%s,%s,%s)
           ON CONFLICT (job_id, tool_use_id) DO UPDATE
           SET subagent_type = EXCLUDED.subagent_type, description = EXCLUDED.description""",
        (job_id, ev.agent, ev.data.get("subagent_type"), ev.data.get("description")),
    )


def task_finished(conn: psycopg.Connection, job_id: UUID, ev: RuntimeEvent) -> None:
    conn.execute(
        """UPDATE agent_task SET status = %s, usage = %s, summary = %s, finished_at = now()
           WHERE job_id = %s AND (tool_use_id = %s OR task_id = %s)""",
        (ev.data.get("status"), Jsonb(ev.data.get("usage")), ev.data.get("summary"), job_id, ev.agent,
         ev.data.get("task_id")),
    )


# --------------------------------------------------------------------------- rate limits

class PgRateLimitStore:
    """RateLimitMonitor store backed by rate_limit_snapshot."""

    def __init__(self, conn: psycopg.Connection) -> None:
        self.conn = conn
        self.job_id: UUID | None = None  # set by the worker for attribution

    def load(self) -> dict[str, Snapshot]:
        rows = self.conn.execute(
            """SELECT DISTINCT ON (rate_limit_type) * FROM rate_limit_snapshot
               ORDER BY rate_limit_type, observed_at DESC"""
        ).fetchall()
        return {
            r["rate_limit_type"]: Snapshot(
                status=r["status"], rate_limit_type=r["rate_limit_type"], utilization=r["utilization"],
                resets_at=int(r["resets_at"].timestamp()) if r["resets_at"] else None,
                overage_status=r["overage_status"], overage_disabled_reason=r["overage_disabled_reason"],
                observed_at=r["observed_at"].timestamp(),
            )
            for r in rows
        }

    def save(self, snap: Snapshot, decision: Decision, reason: str) -> None:
        self.conn.execute(
            """INSERT INTO rate_limit_snapshot (rate_limit_type, status, utilization, resets_at,
                   overage_status, overage_disabled_reason, decision, reason, job_id, observed_at)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (snap.rate_limit_type or "unknown", snap.status, snap.utilization, _ts(snap.resets_at),
             snap.overage_status, snap.overage_disabled_reason, decision.value, reason, self.job_id,
             _ts(snap.observed_at)),
        )


# --------------------------------------------------------------------------- sources & findings

def upsert_source(conn: psycopg.Connection, workspace_id: str, url: str, title: str | None = None) -> UUID:
    canon = canonical_url(url)
    row = conn.execute(
        """INSERT INTO source (workspace_id, url, canonical_url, domain, title) VALUES (%s,%s,%s,%s,%s)
           ON CONFLICT (workspace_id, canonical_url) DO UPDATE SET title = coalesce(source.title, excluded.title)
           RETURNING id""",
        (workspace_id, url, canon, urlsplit(canon).netloc, title),
    ).fetchone()
    return row["id"]


def stage_bundle(conn: psycopg.Connection, job_id: UUID, workspace_id: str,
                 bundle: dict[str, Any]) -> dict[str, Any]:
    """Stage a validated finding bundle. Idempotent per (job, bundle content)."""
    from intelligence.services.sources import clean_title

    key = bundle_key(bundle)
    with conn.transaction():
        row = conn.execute(
            """INSERT INTO finding_bundle (job_id, task_id, status, idempotency_key, payload,
                   open_questions, coverage_gaps)
               VALUES (%s,%s,%s,%s,%s,%s,%s)
               ON CONFLICT (job_id, idempotency_key) DO NOTHING RETURNING id""",
            (job_id, bundle["task_id"], bundle["status"], key, Jsonb(bundle),
             bundle.get("open_questions", []), bundle.get("coverage_gaps", [])),
        ).fetchone()
        if row is None:
            return {"staged": True, "duplicate": True, "idempotency_key": key}
        for i, f in enumerate(bundle["findings"]):
            fid = conn.execute(
                """INSERT INTO finding (bundle_id, job_id, workspace_id, ordinal, statement, scope,
                       limitations, confidence, verification_status)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
                (row["id"], job_id, workspace_id, i, f["statement"], Jsonb(f.get("scope", {})),
                 f.get("limitations", []), f.get("confidence"), f["verification_status"]),
            ).fetchone()["id"]
            for e in f.get("evidence", []):
                conn.execute(
                    """INSERT INTO finding_evidence (finding_id, source_id, locator, relation, excerpt)
                       VALUES (%s,%s,%s,%s,%s)""",
                    (fid, upsert_source(conn, workspace_id, e["url"], clean_title(e.get("title"))), e["locator"], e["relation"],
                     e.get("excerpt")),
                )
    return {"staged": True, "duplicate": False, "idempotency_key": key,
            "bundle_id": str(row["id"]), "findings": len(bundle["findings"])}


def search_claims(conn: psycopg.Connection, workspace_id: str, query: str, limit: int = 10) -> list[dict]:
    """Approved/provisional current claim versions in one workspace (full-text + trigram)."""
    return conn.execute(
        """WITH current AS (
               SELECT DISTINCT ON (cv.claim_id) cv.* FROM claim_version cv
               JOIN claim c ON c.id = cv.claim_id
               WHERE c.workspace_id = %(ws)s ORDER BY cv.claim_id, cv.version DESC)
           SELECT claim_id::text, version, statement, status, confidence, limitations
           FROM current
           WHERE status IN ('provisional', 'reviewed')
             AND (tsv @@ plainto_tsquery('simple', %(q)s) OR statement %% %(q)s)
           ORDER BY greatest(ts_rank(tsv, plainto_tsquery('simple', %(q)s)), similarity(statement, %(q)s)) DESC
           LIMIT %(n)s""",
        {"ws": workspace_id, "q": query, "n": limit},
    ).fetchall()


def save_report(conn: psycopg.Connection, job_id: UUID, workspace_id: str, body: str) -> UUID:
    return conn.execute(
        "INSERT INTO report (job_id, workspace_id, body_md) VALUES (%s,%s,%s) RETURNING id",
        (job_id, workspace_id, body),
    ).fetchone()["id"]
