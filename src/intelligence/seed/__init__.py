"""Seed operation for the initial validation workspaces (design §13.1).

Data-driven and idempotent: a second run creates nothing and never overwrites
user changes. Historical context is stored with consent 'pending' and is not
used until the owner grants it. Seeding never starts a research job.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import psycopg

from intelligence.db import repo

SEED_FILE = Path(__file__).parent / "workspaces.json"


def load() -> dict[str, Any]:
    return json.loads(SEED_FILE.read_text())


def run_seed(conn: psycopg.Connection) -> list[dict[str, Any]]:
    from intelligence.seed.fixtures import load_fixtures

    data = load()
    out = [repo.seed_workspace(conn, w, data["version"]) for w in data["workspaces"]]
    load_fixtures(conn)  # synthetic evaluation library; never starts a job
    return out
