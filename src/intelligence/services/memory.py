"""Memory (design §6): experience memories and recall.

Memories are always workspace-scoped; recall never crosses workspaces, so
personal (wine) memories cannot leak into technical or scientific work.
Corrections append a new record (the old one points to it); privacy deletion
blanks the content and keeps only a tombstone.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from intelligence.db.repo import audit
from intelligence.services import GateError, inbox

FIELDS = ("title", "task_intent", "observation", "outcome", "feedback")


def create(conn: psycopg.Connection, workspace_id: str, *, title: str, provenance: str, task_intent: str = "",
           observation: str = "", outcome: str = "", feedback: str = "", context: dict | None = None,
           skill_version_id: UUID | None = None, execution_id: UUID | None = None, source_ref: str | None = None,
           actor: str = "owner") -> UUID:
    mid = conn.execute(
        """INSERT INTO experience_memory (workspace_id, title, task_intent, observation, outcome, feedback,
               provenance, context, skill_version_id, execution_id, source_ref)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
        (workspace_id, title, task_intent, observation, outcome, feedback, provenance, Jsonb(context or {}),
         skill_version_id, execution_id, source_ref),
    ).fetchone()["id"]
    audit(conn, actor, "memory.created", "experience_memory", mid, provenance=provenance)
    return mid


def correct(conn: psycopg.Connection, memory_id: UUID, changes: dict[str, Any], actor: str = "owner") -> UUID:
    old = conn.execute("SELECT * FROM experience_memory WHERE id = %s AND deleted_at IS NULL",
                       (memory_id,)).fetchone()
    if old is None:
        raise GateError("memory not found")
    if old["superseded_by"]:
        raise GateError("memory already superseded; correct the latest record")
    merged = {k: changes.get(k, old[k]) for k in FIELDS}
    with conn.transaction():
        new_id = create(conn, old["workspace_id"], provenance=old["provenance"], context=old["context"],
                        skill_version_id=old["skill_version_id"], execution_id=old["execution_id"],
                        source_ref=old["source_ref"], actor=actor, **merged)
        conn.execute("UPDATE experience_memory SET superseded_by = %s WHERE id = %s", (new_id, memory_id))
    return new_id


def delete(conn: psycopg.Connection, memory_id: UUID, actor: str = "owner") -> None:
    """Privacy deletion: overrides immutability; leaves a tombstone without content."""
    conn.execute(
        """UPDATE experience_memory SET deleted_at = now(), title = '[deleted]', task_intent = '', observation = '',
               outcome = '', feedback = '', context = '{}' WHERE id = %s""",
        (memory_id,),
    )
    audit(conn, actor, "memory.deleted", "experience_memory", memory_id)


def recall(conn: psycopg.Connection, workspace_id: str, query: str, limit: int = 5,
           include_synthetic: bool = True) -> list[dict[str, Any]]:
    """Current memories in one workspace matching the query (full-text, then trigram)."""
    return conn.execute(
        """SELECT id, title, task_intent, observation, outcome, feedback, provenance, skill_version_id, created_at
           FROM experience_memory
           WHERE workspace_id = %(ws)s AND deleted_at IS NULL AND superseded_by IS NULL
             AND (%(syn)s OR provenance <> 'synthetic')
             AND (tsv @@ plainto_tsquery('simple', %(q)s)
                  OR word_similarity(%(q)s, title || ' ' || observation || ' ' || feedback) > 0.3)
           ORDER BY ts_rank(tsv, plainto_tsquery('simple', %(q)s)) DESC, created_at DESC
           LIMIT %(n)s""",
        {"ws": workspace_id, "q": query, "n": limit, "syn": include_synthetic},
    ).fetchall()


def for_skill(conn: psycopg.Connection, skill_id: UUID, limit: int = 20) -> list[dict[str, Any]]:
    return conn.execute(
        """SELECT m.* FROM experience_memory m JOIN skill_version sv ON sv.id = m.skill_version_id
           WHERE sv.skill_id = %s AND m.deleted_at IS NULL AND m.superseded_by IS NULL
           ORDER BY m.created_at DESC LIMIT %s""",
        (skill_id, limit),
    ).fetchall()


def list_memories(conn: psycopg.Connection, workspace_id: str, q: str | None = None) -> list[dict[str, Any]]:
    if q:
        return recall(conn, workspace_id, q, limit=100)
    return conn.execute(
        """SELECT * FROM experience_memory WHERE workspace_id = %s AND deleted_at IS NULL
           AND superseded_by IS NULL ORDER BY created_at DESC LIMIT 200""",
        (workspace_id,),
    ).fetchall()


def record_feedback(conn: psycopg.Connection, execution_id: UUID, *, verdict: str, rating: int | None = None,
                    correction: str = "", comment: str = "", provenance: str = "user",
                    actor: str = "owner") -> dict[str, Any]:
    """Store feedback; meaningful feedback becomes an experience memory and suggests a reflection.

    Memory extraction is deterministic (design §8): corrections, rejections, low ratings
    and comments are meaningful; a plain 'accepted' without comment is routine history.
    """
    ex = conn.execute(
        """SELECT e.*, s.name AS skill_name FROM skill_execution e JOIN skill s ON s.id = e.skill_id
           WHERE e.id = %s""", (execution_id,)).fetchone()
    if ex is None:
        raise GateError("execution not found")
    fid = conn.execute(
        """INSERT INTO feedback (execution_id, verdict, rating, correction, comment, provenance)
           VALUES (%s,%s,%s,%s,%s,%s) RETURNING id""",
        (execution_id, verdict, rating, correction or None, comment or None, provenance),
    ).fetchone()["id"]
    meaningful = verdict != "accepted" or (rating is not None and rating <= 2) or bool(comment.strip())
    memory_id = None
    if meaningful:
        memory_id = create(
            conn, ex["workspace_id"],
            title=f"{ex['skill_name']}: {verdict}" + (f" ({rating}/5)" if rating else ""),
            task_intent=ex["input"][:500],
            observation=(ex["output"] or "")[:1500],
            outcome=verdict,
            feedback="\n".join(x for x in (correction, comment) if x),
            provenance="synthetic" if provenance == "synthetic" else "observed",
            context={"model": ex["model"], "cli_version": ex["cli_version"], "content_hash": ex["content_hash"],
                     "feedback_id": str(fid)},
            skill_version_id=ex["skill_version_id"], execution_id=execution_id, actor=actor,
        )
        if verdict != "accepted" or (rating is not None and rating <= 2):
            inbox.add(conn, ex["workspace_id"], "reflection_suggested", "skill", ex["skill_id"],
                      f"Reflect on {ex['skill_name']}: new {verdict} feedback", memory_ids=[str(memory_id)])
    audit(conn, actor, "feedback.recorded", "skill_execution", execution_id, verdict=verdict,
          memory_id=str(memory_id) if memory_id else None)
    return {"feedback_id": fid, "memory_id": memory_id}
