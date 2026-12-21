"""Lessons: the teaching layer of wiki pages, learning paths, progress and spaced recall.

Facts in a lesson come only from the topic's claims and cite them as [n]; the rest
is explanation. Check-yourself questions become recall items when the owner marks a
topic learned or rates a question; each item comes back on a widening schedule.
"""

from __future__ import annotations

import re
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg

from intelligence.services import outline

LEVELS = ("basics", "core", "advanced")
# Days until the next review after a correct recall, by step. A miss comes back tomorrow.
INTERVALS = (3, 7, 30, 90, 180)
FIRST_REVIEW_DAYS = INTERVALS[0]

_CITE = re.compile(r"\[(\d{1,3})\]")
_MARK = re.compile(r"«(\d{1,2})»")


def clean_citations(text: str, n: int) -> str:
    """Drop citation markers that point outside the claim list."""
    return _CITE.sub(lambda m: m.group(0) if 1 <= int(m.group(1)) <= n else "", text or "")


def _s(v: Any, limit: int = 4000) -> str:
    return (v if isinstance(v, str) else "").strip()[:limit]


def clean_lesson(raw: dict[str, Any], n_claims: int, slug_ids: dict[str, str]) -> dict[str, Any]:
    """Normalise the model's lesson: valid citations, bounded lists, known prerequisites."""
    cc = lambda t: clean_citations(_s(t, 20000), n_claims).strip()  # noqa: E731
    level = raw.get("level") if raw.get("level") in LEVELS else "core"
    try:
        minutes = max(1, min(60, int(raw.get("minutes") or 0))) or None
    except (TypeError, ValueError):
        minutes = None
    ex = raw.get("example") or {}
    notes = [cc(x) for x in (ex.get("notes") or [])][:9]
    content = _s(ex.get("content"), 8000)
    # Markers past the notes would show as empty badges.
    content = _MARK.sub(lambda m: m.group(0) if 1 <= int(m.group(1)) <= len(notes) else "", content)
    example = None
    if content:
        example = {"title": _s(ex.get("title"), 160), "intro_md": cc(ex.get("intro_md")),
                   "format": "code" if ex.get("format") == "code" else "text",
                   "language": _s(ex.get("language"), 30).lower(), "content": content, "notes": notes,
                   "try_it_md": cc(ex.get("try_it_md"))}
    mistakes = [{"title": _s(m.get("title"), 200), "why_md": cc(m.get("why_md")), "fix": _s(m.get("fix"), 400)}
                for m in (raw.get("mistakes") or []) if _s(m.get("title"))][:6]
    questions = []
    for q in raw.get("questions") or []:
        text, answer = _s(q.get("q"), 600), _s(q.get("answer"), 1200)
        if text and answer:
            claims = sorted({int(c) for c in q.get("claims") or [] if isinstance(c, int) and 1 <= c <= n_claims})
            questions.append({"q": text, "answer": _CITE.sub("", answer).strip(), "claims": claims})
    cheatsheet = [{"label": _s(g.get("label"), 80), "items": [_s(i, 200) for i in g.get("items") or [] if _s(i)][:10]}
                  for g in (raw.get("cheatsheet") or []) if _s(g.get("label"))][:5]
    prereqs = []
    for s in raw.get("prerequisites") or []:
        tid = slug_ids.get(_s(s, 200))
        if tid and tid not in prereqs:
            prereqs.append(tid)
    return {"level": level, "minutes": minutes, "prerequisites": prereqs[:3],
            "goals": [_s(g, 300) for g in raw.get("goals") or [] if _s(g)][:5],
            "idea_md": cc(raw.get("idea_md")), "example": example, "mistakes": mistakes,
            "questions": questions[:8], "cheatsheet": [g for g in cheatsheet if g["items"]],
            "disputes": [cc(d) for d in raw.get("disputes") or [] if _s(d)][:4]}


# --------------------------------------------------------------------------- fact check

def lesson_text(lede: str, body: str, lesson: dict[str, Any]) -> str:
    """The lesson as labelled plain text, for the checker."""
    out = [f"LEDE: {lede}", f"IDEA: {lesson.get('idea_md', '')}", f"BODY:\n{body}"]
    ex = lesson.get("example") or {}
    if ex:
        out += [f"EXAMPLE INTRO: {ex.get('intro_md', '')}", f"EXAMPLE:\n{ex.get('content', '')}"]
        out += [f"EXAMPLE NOTE {i + 1}: {n}" for i, n in enumerate(ex.get("notes") or [])]
        if ex.get("try_it_md"):
            out.append(f"TRY IT: {ex['try_it_md']}")
    for m in lesson.get("mistakes") or []:
        out.append(f"MISTAKE: {m['title']} — {m['why_md']} Fix: {m['fix']}")
    for q in lesson.get("questions") or []:
        out.append(f"QUESTION: {q['q']} ANSWER (claims {q['claims']}): {q['answer']}")
    for g in lesson.get("cheatsheet") or []:
        out.append(f"REFERENCE CARD {g['label']}: " + " | ".join(g["items"]))
    for d in lesson.get("disputes") or []:
        out.append(f"DISPUTE: {d}")
    return "\n".join(out)


def apply_check(lede: str, body: str, lesson: dict[str, Any], issues: list[dict[str, Any]],
                n_claims: int) -> tuple[str, str, dict[str, Any], dict[str, Any]]:
    """Apply the checker's fixes: each issue's exact quote is replaced (or removed) where it first occurs.

    Returns the new lede, body and lesson plus a check record. Quotes not found stay listed as unresolved,
    so the page can still show them as flagged."""
    state = {"lede": lede, "body": body, "lesson": lesson}
    fixed, unresolved = [], []

    def replace_in(node: Any, quote: str, new: str) -> tuple[Any, bool]:
        if isinstance(node, str):
            return (node.replace(quote, new, 1), True) if quote in node else (node, False)
        if isinstance(node, list):
            for i, v in enumerate(node):
                node[i], hit = replace_in(v, quote, new)
                if hit:
                    return node, True
        if isinstance(node, dict):
            for k, v in node.items():
                if k in ("check", "prerequisites", "claims", "level", "format", "language"):
                    continue
                node[k], hit = replace_in(v, quote, new)
                if hit:
                    return node, True
        return node, False

    for it in issues:
        quote = _s(it.get("quote"), 2000)
        if len(quote) < 8:
            continue
        new = clean_citations(_s(it.get("replacement"), 2000), n_claims)
        entry = {"quote": quote[:400], "problem": _s(it.get("problem"), 40), "explanation": _s(it.get("explanation"), 400),
                 "replacement": new[:400]}
        hit = False
        # The quote as given, then without what the checker may have copied around it: a field label in front
        # ("WHY PEOPLE THINK SO: ") or wrapping brackets or quotation marks.
        bare = re.sub(r"^[A-Z][A-Z ]{3,}\d*: ", "", quote)
        while len(bare) > 1 and (bare[0], bare[-1]) in (("(", ")"), ('"', '"'), ("“", "”")):
            bare = bare[1:-1].strip()
        for q in dict.fromkeys([quote, bare]):
            # A deleted sentence takes one neighbouring space with it.
            for target in ([q] if new else [q + " ", " " + q, q]):
                for key in ("body", "lede", "lesson"):
                    state[key], hit = replace_in(state[key], target, new)
                    if hit:
                        break
                if hit:
                    break
            if hit or len(bare) < 8:
                break
        (fixed if hit else unresolved).append(entry)
    record = {"status": "checked", "issues": len(fixed) + len(unresolved), "fixed": fixed, "unresolved": unresolved}
    return state["lede"].strip(), state["body"].strip(), state["lesson"], record


# --------------------------------------------------------------------------- path and progress

def _latest_lesson(conn: psycopg.Connection, topic_id: Any) -> dict[str, Any] | None:
    r = conn.execute("SELECT lesson FROM topic_article WHERE topic_id = %s ORDER BY version DESC LIMIT 1",
                     (topic_id,)).fetchone()
    return (r or {}).get("lesson")


PATH_MAX = 25


def _family_size(conn: psycopg.Connection, root: Any) -> int:
    return conn.execute(
        """WITH RECURSIVE fam AS (SELECT id, 0 AS d FROM topic WHERE id = %s
               UNION ALL SELECT t.id, fam.d + 1 FROM topic t JOIN fam ON t.parent_id = fam.id
               WHERE fam.d < 6 AND t.kind = 'topic' AND t.status <> 'redirect')
           SELECT count(*) AS n FROM fam""", (root,)).fetchone()["n"]


def learning_path(conn: psycopg.Connection, topic: dict[str, Any]) -> dict[str, Any] | None:
    """The topic's chapter in learning order (see outline.in_order). None when the topic stands alone."""
    if topic.get("kind") == "gap":
        return None
    root = topic
    for _ in range(6):
        if not root.get("parent_id"):
            break
        up = conn.execute("SELECT id, title, parent_id FROM topic WHERE id = %s", (root["parent_id"],)).fetchone()
        if up is None or _family_size(conn, up["id"]) > PATH_MAX:
            break  # in a large encyclopedia the path is the part around the page, not everything under "Wine"
        root = up
    rows = conn.execute(
        """WITH RECURSIVE fam AS (
               SELECT id, title, parent_id, 0 AS depth FROM topic WHERE id = %(r)s
               UNION ALL SELECT t.id, t.title, t.parent_id, fam.depth + 1 FROM topic t JOIN fam ON t.parent_id = fam.id
               WHERE fam.depth < 5 AND t.kind = 'topic' AND t.status <> 'redirect')
           SELECT fam.id, fam.title, fam.parent_id, a.lesson, p.learned_at FROM fam
           LEFT JOIN LATERAL (SELECT lesson FROM topic_article x WHERE x.topic_id = fam.id
                              ORDER BY version DESC LIMIT 1) a ON true
           LEFT JOIN topic_progress p ON p.topic_id = fam.id""", {"r": root["id"]}).fetchall()
    if len(rows) < 2:
        return None
    pages = outline.in_order([{**r, "level": (r["lesson"] or {}).get("level"),
                               "needs": (r["lesson"] or {}).get("prerequisites")} for r in rows])
    steps = [{"id": p["id"], "title": p["title"], "parent_id": p["parent_id"], "depth": p["depth"],
              "level": p["level"], "minutes": (p["lesson"] or {}).get("minutes"),
              "learned": p["learned_at"] is not None, "current": p["id"] == topic["id"]} for p in pages]
    return {"title": root["title"], "root_id": root["id"], "steps": steps,
            "learned": sum(s["learned"] for s in steps)}


def set_learned(conn: psycopg.Connection, topic_id: UUID, learned: bool) -> dict[str, Any]:
    with conn.transaction():
        if not learned:
            conn.execute("DELETE FROM topic_progress WHERE topic_id = %s", (topic_id,))
            n = conn.execute("UPDATE recall_item SET retired = true WHERE topic_id = %s AND NOT retired",
                             (topic_id,)).rowcount
            return {"learned": False, "retired": n}
        conn.execute("INSERT INTO topic_progress (topic_id) VALUES (%s) ON CONFLICT DO NOTHING", (topic_id,))
        return {"learned": True, **sync_recall(conn, topic_id)}


def _article_questions(conn: psycopg.Connection, topic_id: UUID) -> tuple[list[dict[str, Any]], list[Any]]:
    art = conn.execute("SELECT lesson, claim_version_ids FROM topic_article WHERE topic_id = %s "
                       "ORDER BY version DESC LIMIT 1", (topic_id,)).fetchone()
    if not art or not art["lesson"]:
        return [], []
    claim_of = {r["id"]: r["claim_id"] for r in conn.execute(
        "SELECT id, claim_id FROM claim_version WHERE id = ANY(%s::uuid[])", (art["claim_version_ids"],))}
    versions = art["claim_version_ids"]
    return art["lesson"].get("questions") or [], [
        [claim_of.get(versions[n - 1]) for n in q.get("claims") or [] if 0 < n <= len(versions)]
        for q in art["lesson"].get("questions") or []]


def sync_recall(conn: psycopg.Connection, topic_id: UUID) -> dict[str, int]:
    """For a learned topic: add the lesson's questions as recall items, retire ones it dropped."""
    if not conn.execute("SELECT 1 FROM topic_progress WHERE topic_id = %s", (topic_id,)).fetchone():
        return {"added": 0, "retired": 0}
    questions, claims = _article_questions(conn, topic_id)
    added = 0
    for q, cids in zip(questions, claims):
        added += conn.execute(
            """INSERT INTO recall_item (topic_id, question, answer, claim_ids, due_at)
               VALUES (%s, %s, %s, %s::uuid[], now() + %s) ON CONFLICT (topic_id, question)
               DO UPDATE SET answer = EXCLUDED.answer, claim_ids = EXCLUDED.claim_ids, retired = false
               WHERE recall_item.retired""",
            (topic_id, q["q"], q["answer"], [str(c) for c in cids if c], timedelta(days=FIRST_REVIEW_DAYS))
        ).rowcount
    retired = conn.execute(
        "UPDATE recall_item SET retired = true WHERE topic_id = %s AND NOT retired AND NOT (question = ANY(%s))",
        (topic_id, [q["q"] for q in questions])).rowcount
    return {"added": added, "retired": retired}


def _schedule(step: int, result: str) -> tuple[int, timedelta]:
    if result == "not":
        return 0, timedelta(days=1)
    nxt = min(step + 1, len(INTERVALS) - 1)
    return nxt, timedelta(days=INTERVALS[step if step < len(INTERVALS) else -1])


def rate(conn: psycopg.Connection, item_id: UUID, result: str) -> dict[str, Any] | None:
    it = conn.execute("SELECT * FROM recall_item WHERE id = %s", (item_id,)).fetchone()
    if it is None:
        return None
    step, wait = _schedule(it["step"], result)
    return conn.execute(
        """UPDATE recall_item SET step = %s, due_at = now() + %s, last_result = %s, reviews = reviews + 1
           WHERE id = %s RETURNING id, step, due_at, last_result""", (step, wait, result, item_id)).fetchone()


def rate_question(conn: psycopg.Connection, topic_id: UUID, index: int, result: str) -> dict[str, Any] | None:
    """A rating from the lesson's check-yourself section: creates or updates the item."""
    questions, claims = _article_questions(conn, topic_id)
    if not 0 <= index < len(questions):
        return None
    q = questions[index]
    it = conn.execute(
        """INSERT INTO recall_item (topic_id, question, answer, claim_ids, due_at) VALUES (%s,%s,%s,%s::uuid[], now())
           ON CONFLICT (topic_id, question) DO UPDATE SET retired = false RETURNING id""",
        (topic_id, q["q"], q["answer"], [str(c) for c in claims[index] if c])).fetchone()
    return rate(conn, it["id"], result)


def ratings(conn: psycopg.Connection, topic_id: UUID) -> dict[str, str]:
    """Last result per question text, for showing earlier answers on the lesson."""
    return {r["question"]: r["last_result"] for r in conn.execute(
        "SELECT question, last_result FROM recall_item WHERE topic_id = %s AND NOT retired AND last_result IS NOT NULL",
        (topic_id,))}


def due(conn: psycopg.Connection, ws: str, limit: int = 50) -> dict[str, Any]:
    items = conn.execute(
        """SELECT r.id, r.question, r.answer, r.step, r.reviews, r.due_at, r.last_result,
                  t.id AS topic_id, t.title AS topic_title
           FROM recall_item r JOIN topic t ON t.id = r.topic_id
           WHERE t.workspace_id = %s AND NOT r.retired AND r.due_at <= now()
           ORDER BY r.due_at LIMIT %s""", (ws, limit)).fetchall()
    stats = conn.execute(
        """SELECT count(*) FILTER (WHERE r.due_at <= now()) AS due,
                  count(*) FILTER (WHERE r.due_at > now() AND r.due_at <= now() + interval '1 day') AS tomorrow,
                  count(*) AS total, min(r.due_at) FILTER (WHERE r.due_at > now()) AS next_at
           FROM recall_item r JOIN topic t ON t.id = r.topic_id
           WHERE t.workspace_id = %s AND NOT r.retired""", (ws,)).fetchone()
    learned = conn.execute("""SELECT count(*) n FROM topic_progress p JOIN topic t ON t.id = p.topic_id
                              WHERE t.workspace_id = %s""", (ws,)).fetchone()["n"]
    return {"items": items, **stats, "learned_topics": learned}


def research_for_topic(conn: psycopg.Connection, topic_id: UUID) -> list[dict[str, Any]]:
    """Research started from this topic's open questions, latest per question."""
    return conn.execute(
        """SELECT DISTINCT ON (j.input->>'question') j.id, j.status, j.created_at, j.input->>'question' AS question,
                  (SELECT count(*) FROM finding f WHERE f.job_id = j.id AND f.review_status = 'staged'
                     AND f.duplicate_of IS NULL) AS pending
           FROM research_job j WHERE j.kind = 'research' AND j.input->>'topic_id' = %s
           ORDER BY j.input->>'question', j.created_at DESC""", (str(topic_id),)).fetchall()
