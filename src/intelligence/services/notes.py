"""Notes to a research run: the owner adds a thought while the agents work, and the lead picks it up.

A note written before the run starts goes in with the request. A later one is handed to the running session, which
confirms when the agent has read it. A session that starts over (after a pause or an error) gets every note again.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg

from intelligence.db import repo

KINDS = ("research", "maintenance")
OPEN = ("draft", "queued", "running", "paused")  # a run in one of these can still take a note


def of_job(conn: psycopg.Connection, job_id: UUID | str) -> list[dict[str, Any]]:
    return conn.execute("SELECT id, text, created_at, read_at FROM run_note WHERE job_id = %s ORDER BY created_at, id",
                        (job_id,)).fetchall()


def add(conn: psycopg.Connection, job_id: UUID | str, text: str) -> dict[str, Any] | None:
    """None when the run no longer takes notes."""
    row = conn.execute(
        "INSERT INTO run_note (job_id, text) SELECT id, %s FROM research_job WHERE id = %s AND kind = ANY(%s) "
        "AND status = ANY(%s) RETURNING id, text, created_at, read_at",
        (text.strip(), job_id, list(KINDS), list(OPEN))).fetchone()
    if row:
        repo.audit(conn, "user", "note.added", "research_job", job_id, note_id=str(row["id"]))
    return row


def copy(conn: psycopg.Connection, old: UUID | str, new: UUID | str) -> None:
    """A run that is tried again starts with the notes of the first try."""
    conn.execute("INSERT INTO run_note (job_id, text, created_at) SELECT %s, text, created_at FROM run_note "
                 "WHERE job_id = %s", (new, old))


class NoteBox:
    """One session's view of a run's notes. ``given`` are the ones already in its prompt."""

    def __init__(self, conn: psycopg.Connection, job_id: UUID | str, *, alone: bool) -> None:
        self.conn, self.job_id, self.alone = conn, job_id, alone
        self.given = of_job(conn, job_id)
        self._seen = {n["id"] for n in self.given}

    def new(self) -> list[tuple[str, str]]:
        """Notes the session has not been handed yet, as (id, message)."""
        from intelligence.profiles import note_message

        rows = [n for n in of_job(self.conn, self.job_id) if n["id"] not in self._seen]
        self._seen |= {n["id"] for n in rows}
        return [(str(n["id"]), note_message(n["text"], alone=self.alone)) for n in rows]

    def started(self) -> list[str]:
        """The session runs, so the notes in its prompt are read. Returns those read for the first time."""
        fresh = [str(n["id"]) for n in self.given if n["read_at"] is None]
        self.given = []
        for i in fresh:
            self.read(i)
        return fresh

    def read(self, note_id: str) -> None:
        self.conn.execute("UPDATE run_note SET read_at = clock_timestamp() WHERE id = %s AND read_at IS NULL", (note_id,))
