"""The wiki's outline: chapters, their pages, and the pages under those.

A chapter is a page at the top. The tree has at most three levels. Chapters follow the
order the organiser gave them; inside a chapter the order is the learning order.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg

LEVELS = 3
_RANK = {"basics": 0, "core": 1, "advanced": 2}

# A banner helps to recognise a subject. Pages on the first two levels that have pages under them get one by
# themselves; the owner can have one drawn for any other page. Every banner that exists is shown. For the topic ``t``.
GETS_BANNER = """(EXISTS (SELECT 1 FROM topic kid WHERE kid.parent_id = t.id AND kid.kind = 'topic')
    AND NOT EXISTS (SELECT 1 FROM topic up WHERE up.id = t.parent_id AND up.parent_id IS NOT NULL))"""


def gets_banner(conn: psycopg.Connection, topic_id: UUID | str) -> bool:
    """Whether a banner is drawn for this page without being asked for."""
    row = conn.execute(f"SELECT {GETS_BANNER} AS yes FROM topic t WHERE t.id = %s", (topic_id,)).fetchone()
    return bool(row and row["yes"])


def in_order(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The rows as a reader meets them, each with its ``depth``: a page, then everything under it.

    Rows need id, parent_id and title; position, level and needs (ids of prerequisites) are used when given.
    Beside each other, pages go by level, then prerequisites first, then title.
    """
    by_id = {str(r["id"]): r for r in rows}
    kids: dict[str, list[str]] = {}
    roots = []
    for k, r in by_id.items():
        up = str(r["parent_id"]) if r.get("parent_id") else ""
        (kids.setdefault(up, []) if up in by_id else roots).append(k)

    def family(k: str, seen: set[str]) -> set[str]:
        if k not in seen:
            seen.add(k)
            for x in kids.get(k, []):
                family(x, seen)
        return seen

    fam = {k: family(k, set()) for k in by_id}

    def siblings(ks: list[str]) -> list[str]:
        left = sorted(ks, key=lambda k: (_RANK.get(by_id[k].get("level") or "", 1), by_id[k]["title"].lower()))
        needs = {k: {str(n) for x in fam[k] for n in by_id[x].get("needs") or []} for k in ks}
        out: list[str] = []
        while left:  # prerequisites first; a circle falls back to the plain order
            nxt = next((k for k in left if not any(o != k and needs[k] & fam[o] for o in left)), left[0])
            out.append(nxt)
            left.remove(nxt)
        return out

    out: list[dict[str, Any]] = []
    done: set[str] = set()

    def walk(k: str, depth: int) -> None:
        if k in done:
            return
        done.add(k)
        out.append({**by_id[k], "depth": depth})
        for x in siblings(kids.get(k, [])):
            walk(x, depth + 1)

    def chapter(k: str) -> tuple[Any, ...]:
        p = by_id[k].get("position")
        return (p is None, p or 0, -len(fam[k]), by_id[k]["title"].lower())

    for k in sorted(roots, key=chapter):
        walk(k, 0)
    for k in by_id:  # pages that point at each other have no root; they are still shown
        walk(k, 0)
    return out


def tidy(conn: psycopg.Connection, ws: str) -> None:
    """Keep the tree sound: no circles, at most three levels, and gaps directly under a chapter."""
    rows = conn.execute("SELECT id, parent_id, kind FROM topic WHERE workspace_id = %s ORDER BY created_at, id",
                        (ws,)).fetchall()
    up = {r["id"]: r["parent_id"] for r in rows}
    pages = {r["id"] for r in rows if r["kind"] == "topic"}
    was = dict(up)

    def above(k: Any) -> list[Any]:
        chain: list[Any] = []
        while (k := up.get(k)) is not None and k not in chain:
            chain.append(k)
        return chain

    for k in up:
        if up[k] is not None and (up[k] not in pages or k in above(k)):
            up[k] = None
    for k in up:
        limit = LEVELS - 1 if k in pages else 1
        while len(above(k)) > limit:
            up[k] = up[up[k]]
    for k, parent in up.items():
        if parent != was[k]:
            conn.execute("UPDATE topic SET parent_id = %s WHERE id = %s", (parent, k))
