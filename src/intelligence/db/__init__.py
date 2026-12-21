"""Postgres access: connection and migrations.

DSN comes from INTELLIGENCE_DSN (default: local socket, database `intelligence`).
Connections are autocommit so runtime events are durable as they arrive;
multi-statement writes use explicit transactions.
"""

from __future__ import annotations

import os
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

DEFAULT_DSN = "postgresql:///intelligence"
MIGRATIONS = Path(__file__).parent / "migrations"


def dsn() -> str:
    return os.environ.get("INTELLIGENCE_DSN", DEFAULT_DSN)


def connect(conninfo: str | None = None) -> psycopg.Connection:
    return psycopg.connect(conninfo or dsn(), autocommit=True, row_factory=dict_row)


def migrate(conn: psycopg.Connection) -> list[str]:
    """Apply pending migrations in filename order. Returns the versions applied."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migration ("
        " version text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
    )
    done = {r["version"] for r in conn.execute("SELECT version FROM schema_migration")}
    applied = []
    for path in sorted(MIGRATIONS.glob("*.sql")):
        if path.stem in done:
            continue
        with conn.transaction():
            conn.execute(path.read_text())
            conn.execute("INSERT INTO schema_migration (version) VALUES (%s)", (path.stem,))
        applied.append(path.stem)
    return applied
