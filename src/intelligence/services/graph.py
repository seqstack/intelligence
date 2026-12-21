"""Unified logical graph (design §2, §9) built from relational tables, plus global search."""

from __future__ import annotations

from typing import Any

import psycopg


def workspace_graph(conn: psycopg.Connection, workspace_id: str, limit: int = 400) -> dict[str, Any]:
    nodes: dict[str, dict[str, Any]] = {}
    edges: list[dict[str, Any]] = []

    def node(id_: Any, type_: str, label: str, **extra: Any) -> str:
        key = f"{type_}:{id_}"
        nodes.setdefault(key, {"id": key, "type": type_, "label": label[:90], **extra})
        return key

    claims = conn.execute(
        """SELECT DISTINCT ON (cv.claim_id) cv.claim_id, cv.id, cv.statement, cv.status FROM claim_version cv
           JOIN claim c ON c.id = cv.claim_id WHERE c.workspace_id = %s ORDER BY cv.claim_id, cv.version DESC""",
        (workspace_id,)).fetchall()
    for c in claims:
        node(c["claim_id"], "claim", c["statement"], status=c["status"])
    for e in conn.execute(
        """SELECT DISTINCT cv.claim_id, s.id, s.domain, s.url, e.relation FROM evidence_link e
           JOIN claim_version cv ON cv.id = e.claim_version_id JOIN source s ON s.id = e.source_id
           JOIN claim c ON c.id = cv.claim_id WHERE c.workspace_id = %s""", (workspace_id,)):
        src = node(e["id"], "source", e["domain"], url=e["url"])
        edges.append({"from": src, "to": f"claim:{e['claim_id']}", "type": e["relation"].upper()})
    for s in conn.execute("SELECT id, name FROM skill WHERE workspace_id = %s", (workspace_id,)):
        node(s["id"], "skill", s["name"])
    for d in conn.execute(
        """SELECT DISTINCT sv.skill_id, cv.claim_id FROM skill_dependency d JOIN skill_version sv
           ON sv.id = d.skill_version_id JOIN claim_version cv ON cv.id = d.claim_version_id
           JOIN skill s ON s.id = sv.skill_id WHERE s.workspace_id = %s""", (workspace_id,)):
        edges.append({"from": f"skill:{d['skill_id']}", "to": f"claim:{d['claim_id']}", "type": "DEPENDS_ON"})
    for m in conn.execute(
        """SELECT m.id, m.title, sv.skill_id FROM experience_memory m LEFT JOIN skill_version sv
           ON sv.id = m.skill_version_id WHERE m.workspace_id = %s AND m.deleted_at IS NULL
           AND m.superseded_by IS NULL ORDER BY m.created_at DESC LIMIT 60""", (workspace_id,)):
        mk = node(m["id"], "memory", m["title"])
        if m["skill_id"]:
            edges.append({"from": mk, "to": f"skill:{m['skill_id']}", "type": "USED_VERSION"})
    for d in conn.execute(
        """SELECT id, object_id, object_type, decision, summary, evidence FROM change_decision
           WHERE workspace_id = %s AND object_type = 'skill' ORDER BY decided_at DESC LIMIT 60""", (workspace_id,)):
        dk = node(d["id"], "decision", f"{d['decision']}: {d['summary']}")
        edges.append({"from": dk, "to": f"skill:{d['object_id']}", "type": "CHANGED"})
        for mid in (d["evidence"] or {}).get("memories", []):
            if f"memory:{mid}" in nodes:
                edges.append({"from": dk, "to": f"memory:{mid}", "type": "MOTIVATED_BY"})
    for p in conn.execute(
        """SELECT DISTINCT ON (p.id) p.id, pv.statement, pv.status FROM principle p JOIN principle_version pv
           ON pv.principle_id = p.id WHERE p.workspace_id = %s OR p.workspace_id IS NULL
           ORDER BY p.id, pv.version DESC""", (workspace_id,)):
        node(p["id"], "principle", p["statement"], status=p["status"])
    keep = dict(list(nodes.items())[:limit])
    return {"nodes": list(keep.values()),
            "edges": [e for e in edges if e["from"] in keep and e["to"] in keep]}


def search(conn: psycopg.Connection, workspace_id: str, q: str) -> list[dict[str, Any]]:
    """Typed results across object kinds, all scoped to one workspace (plus global principles)."""
    like = f"%{q}%"
    from intelligence.services.wiki import search_topics
    out: list[dict[str, Any]] = [{"type": "topic", "id": t["id"], "label": t["title"], "status": t["kind"],
                                  "summary": t["summary"]} for t in search_topics(conn, workspace_id, q)]
    for r in conn.execute(
        """SELECT DISTINCT ON (cv.claim_id) cv.claim_id AS id, cv.statement AS label, cv.status
           FROM claim_version cv JOIN claim c ON c.id = cv.claim_id
           WHERE c.workspace_id = %s AND (cv.tsv @@ plainto_tsquery('simple', %s) OR cv.statement ILIKE %s)
           ORDER BY cv.claim_id, cv.version DESC LIMIT 15""", (workspace_id, q, like)):
        out.append({"type": "claim", **r})
    for r in conn.execute(
        """SELECT s.id, s.name AS label FROM skill s WHERE s.workspace_id = %s AND (s.name ILIKE %s OR EXISTS (
               SELECT 1 FROM skill_version v WHERE v.skill_id = s.id AND v.description ILIKE %s)) LIMIT 10""",
        (workspace_id, like, like)):
        out.append({"type": "skill", **r})
    for r in conn.execute(
        """SELECT id, title AS label, provenance FROM experience_memory WHERE workspace_id = %s
           AND deleted_at IS NULL AND superseded_by IS NULL
           AND (tsv @@ plainto_tsquery('simple', %s) OR title ILIKE %s) LIMIT 10""", (workspace_id, q, like)):
        out.append({"type": "memory", **r})
    for r in conn.execute(
        """SELECT DISTINCT ON (p.id) p.id, pv.statement AS label, pv.status FROM principle p
           JOIN principle_version pv ON pv.principle_id = p.id
           WHERE (p.workspace_id = %s OR p.workspace_id IS NULL) AND pv.statement ILIKE %s
           ORDER BY p.id, pv.version DESC LIMIT 10""", (workspace_id, like)):
        out.append({"type": "principle", **r})
    for r in conn.execute(
        """SELECT f.id, f.statement AS label, f.review_status AS status, f.job_id FROM finding f
           WHERE f.workspace_id = %s AND f.statement ILIKE %s ORDER BY f.id DESC LIMIT 10""",
        (workspace_id, like)):
        out.append({"type": "finding", **r})
    for r in conn.execute(
        """SELECT id, title AS label, status, kind FROM research_job WHERE workspace_id = %s
           AND (title ILIKE %s OR prompt ILIKE %s) ORDER BY created_at DESC LIMIT 10""", (workspace_id, like, like)):
        out.append({"type": "job", **r})
    return out
