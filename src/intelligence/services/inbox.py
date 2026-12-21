"""Unified review inbox (design §8): one place for everything awaiting a human."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb


def add(conn: psycopg.Connection, workspace_id: str | None, kind: str, object_type: str, object_id: UUID,
        title: str, **detail: Any) -> None:
    """Open an item unless an open item for the same (kind, object) already exists."""
    if "memory_ids" in detail:  # accumulate rather than overwrite
        prev = conn.execute("SELECT detail FROM inbox_item WHERE kind = %s AND object_id = %s AND status = 'open'",
                            (kind, object_id)).fetchone()
        if prev:
            detail["memory_ids"] = sorted(set(prev["detail"].get("memory_ids", [])) | set(detail["memory_ids"]))
    conn.execute(
        """INSERT INTO inbox_item (workspace_id, kind, object_type, object_id, title, detail)
           VALUES (%s,%s,%s,%s,%s,%s)
           ON CONFLICT (kind, object_id) WHERE status = 'open' DO UPDATE
           SET title = EXCLUDED.title, detail = inbox_item.detail || EXCLUDED.detail""",
        (workspace_id, kind, object_type, object_id, title, Jsonb(_jsonable(detail))),
    )


def resolve(conn: psycopg.Connection, kind: str, object_id: UUID, status: str = "resolved") -> None:
    conn.execute(
        "UPDATE inbox_item SET status = %s, resolved_at = now() WHERE kind = %s AND object_id = %s AND status = 'open'",
        (status, kind, object_id),
    )


def resolve_id(conn: psycopg.Connection, item_id: UUID, status: str = "resolved") -> None:
    conn.execute("UPDATE inbox_item SET status = %s, resolved_at = now() WHERE id = %s", (status, item_id))


def list_open(conn: psycopg.Connection, workspace_id: str | None = None) -> list[dict[str, Any]]:
    return conn.execute(
        """SELECT * FROM inbox_item WHERE status = 'open' AND (%(ws)s::text IS NULL OR workspace_id = %(ws)s
                  OR workspace_id IS NULL)
           ORDER BY created_at DESC""",
        {"ws": workspace_id},
    ).fetchall()


def _jsonable(v: Any) -> Any:
    import json

    return json.loads(json.dumps(v, default=str))
