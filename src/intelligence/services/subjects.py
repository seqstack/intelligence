"""One encyclopedia. Everything the owner researches is filed in one place, and the encyclopedia's areas (made by the
organiser) are the only way it is organised. Older installs kept separate subjects: unify() folds them into one,
once, when the app starts."""

from __future__ import annotations

from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from intelligence.db import repo

MAIN = "main"
NAME = "Encyclopedia"
ABOUT = "Everything you have researched, in one encyclopedia."
DEFAULT_POLICY = "Prefer primary and peer-reviewed sources."

# Unique keys that include the workspace: when two subjects share a key, the later one is renamed.
_RENAME = (("skill", "slug"), ("eval_case", "name"), ("seed_context", "seed_key"))


def main(conn: psycopg.Connection) -> dict[str, Any]:
    """The one place research is filed: the encyclopedia, made if there is none yet."""
    row = conn.execute("SELECT * FROM workspace ORDER BY id <> %s, (config->>'rollout_order')::int NULLS LAST, "
                       "created_at LIMIT 1", (MAIN,)).fetchone()
    if row:
        return row
    return conn.execute("INSERT INTO workspace (id, name, kind, description, config) VALUES (%s,%s,'other',%s,%s) "
                        "RETURNING *", (MAIN, NAME, ABOUT, Jsonb({"rollout_order": 1}))).fetchone()


def start(conn: psycopg.Connection, question: str, mode: str) -> dict[str, Any]:
    """Start research on a question. The organiser places what it finds in the encyclopedia."""
    with conn.transaction():
        ws = main(conn)
        jid = repo.enqueue_job(conn, ws["id"], question, mode=mode)
    return {"id": jid, "workspace_id": ws["id"]}


def _merged_config(rows: list[dict[str, Any]]) -> dict[str, Any]:
    cfgs = [(w, w["config"] or {}) for w in rows]
    union = lambda k: sorted({x for _, c in cfgs for x in c.get(k) or []})  # noqa: E731
    policies = [f"For {w['name']}: {c['source_policy']}" for w, c in cfgs if c.get("source_policy")]
    config: dict[str, Any] = {"rollout_order": 1, "unified_from": [w["id"] for w in rows],
                              "source_policy": " ".join([DEFAULT_POLICY, *policies])}
    for k in ("capabilities", "wiki_exclusions", "banner_styles_excluded"):
        if union(k):
            config[k] = union(k)
    # A switch the owner turned off anywhere stays off: they chose to see those things themselves.
    for k in ("auto_publish", "auto_wiki", "auto_skills", "auto_verify"):
        if any(c.get(k) is False for _, c in cfgs):
            config[k] = False
    return config


def unify(conn: psycopg.Connection) -> dict[str, Any] | None:
    """Fold every subject into the one encyclopedia, with all it holds. Nothing is lost: where two subjects used the
    same name for something, the later one is renamed; a source kept twice is kept once. Does nothing when there is
    only one. Returns what it did."""
    rows = conn.execute("SELECT * FROM workspace ORDER BY (config->>'rollout_order')::int NULLS LAST, created_at"
                        ).fetchall()
    if len(rows) < 2 and (not rows or rows[0]["id"] == MAIN):
        return None
    with conn.transaction():
        conn.execute("LOCK TABLE workspace IN EXCLUSIVE MODE")
        olds = [w for w in rows if w["id"] != MAIN]
        conn.execute(
            """INSERT INTO workspace (id, name, kind, description, config) VALUES (%s,%s,'other',%s,%s)
               ON CONFLICT (id) DO UPDATE SET config = workspace.config || EXCLUDED.config, updated_at = now()""",
            (MAIN, NAME, ABOUT, Jsonb(_merged_config(rows))))
        tables = [r["table_name"] for r in conn.execute(
            """SELECT c.table_name FROM information_schema.columns c JOIN information_schema.tables t
                 ON t.table_name = c.table_name AND t.table_schema = c.table_schema AND t.table_type = 'BASE TABLE'
               WHERE c.column_name = 'workspace_id' AND c.table_schema = current_schema() ORDER BY 1""")]
        # Same name in two subjects: the later subject's one gets the subject's id on the end.
        for table, col in _RENAME:
            conn.execute(
                f"""UPDATE {table} x SET {col} = x.{col} || '-' || x.workspace_id FROM (
                      SELECT id, row_number() OVER (PARTITION BY {col} ORDER BY array_position(%s, workspace_id)) AS n
                      FROM {table}) d WHERE d.id = x.id AND d.n > 1""", ([w["id"] for w in rows],))
        conn.execute(
            """UPDATE topic x SET slug = x.slug || '-' || x.workspace_id FROM (
                 SELECT id, row_number() OVER (PARTITION BY slug ORDER BY array_position(%s, workspace_id)) AS n
                 FROM topic WHERE type_key IS NULL) d WHERE d.id = x.id AND d.n > 1""", ([w["id"] for w in rows],))
        # A source kept in two subjects: the evidence points at the first, the copy goes.
        dups = conn.execute(
            """SELECT s.id AS old, k.id AS keep FROM source s JOIN LATERAL (
                 SELECT id FROM source o WHERE o.canonical_url = s.canonical_url
                 ORDER BY o.first_seen_at, o.id LIMIT 1) k ON k.id <> s.id""").fetchall()
        for d in dups:
            for t in ("finding_evidence", "evidence_link"):
                conn.execute(f"UPDATE {t} SET source_id = %(keep)s WHERE source_id = %(old)s", d)
            conn.execute("DELETE FROM source WHERE id = %(old)s", d)
        conn.execute("DELETE FROM subject_page a USING subject_page b WHERE a.topic_id = b.topic_id "
                     "AND a.workspace_id > b.workspace_id")
        for t in tables:
            conn.execute(f"UPDATE {t} SET workspace_id = %s WHERE workspace_id IS DISTINCT FROM %s "
                         "AND workspace_id IS NOT NULL", (MAIN, MAIN))
        conn.execute("DELETE FROM workspace WHERE id <> %s", (MAIN,))
        repo.audit(conn, "system", "workspace.unified", "workspace", MAIN, merged=[w["id"] for w in olds],
                   sources_merged=len(dups))
    return {"merged": [w["id"] for w in olds], "sources_merged": len(dups)}
