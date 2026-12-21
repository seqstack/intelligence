"""The encyclopedia: one set of typed pages shared by every subject.

* A page exists because its subject deserves one (a reader would look it up by name), never because of how many
  claims it holds. It has a type (page_type), an outline of sections (some of them summaries of subpages, "Main
  article: X"), one place in the tree (parent_id), categories and see-also links.
* Page types: a built-in set, extended by types the organiser proposes. A proposed type always extends a built-in
  one and is saved once, so every later page of that kind looks alike. The owner can rename, edit or merge types;
  the organiser never overrides those edits.
* Claims are placed on a page, in a section or a fact box field (claim_topic.section / field).
* Pages are never silently lost: a merged or replaced page becomes a redirect, and what hung on it (claims, the
  owner's progress, recall questions, skills, subject links) moves to its new home.
* Scope: during a rebuild the new pages are drafts beside the old wiki; otherwise the organiser works on live pages.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from intelligence.db.repo import audit
from intelligence.services import GateError
from intelligence.services.wiki import slugify

LEVELS = 6  # an encyclopedia nests deeper than a book: Food and drink › Wine › Jura wine › Producers › Domaine Tissot

# Learning blocks a page type can have. A lesson only gets the blocks of its type.
BLOCKS: dict[str, str] = {
    "idea": "The idea in one minute: the mental model that makes the facts make sense",
    "example:worked": "Worked example: one hypothetical case worked through step by step",
    "example:case": "Case in point: one real case from the claims that shows the idea at work",
    "example:try": "Try it: a hands-on exercise the reader can do (tasting, observing, measuring)",
    "example:compare": "Compare: a table setting this page against similar pages, from their claims",
    "misconceptions": "Misconceptions: what readers of this subject often believe, and what the claims say",
    "pitfalls": "Pitfalls: what goes wrong when doing this, and what to do instead",
    "questions": "Check yourself: questions for retrieval practice",
    "reference_card": "Reference card: names, thresholds and rules to remember",
    "open_questions": "Open questions: things the field itself hasn't settled",
    "not_yet_checked": "Not yet checked: what we haven't verified yet about this subject",
}
EXAMPLES = ("example:worked", "example:case", "example:try", "example:compare")


# --------------------------------------------------------------------------- page types

def _resolve(t: dict[str, Any], by_key: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """A type with what it inherits: sections and blocks come from the type it extends when it has none."""
    base = by_key.get(t["extends"] or "")
    out = dict(t)
    if base:
        base = _resolve(base, by_key)
        out["sections"] = t["sections"] or base["sections"]
        out["blocks"] = t["blocks"] or base["blocks"]
        out["infobox"] = t["infobox"] or base["infobox"]
        out["root"] = base.get("root") or base["key"]
    else:
        out["root"] = t["key"]
    return out


def all_types(conn: psycopg.Connection) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM page_type ORDER BY builtin DESC, name").fetchall()
    by_key = {r["key"]: r for r in rows}
    return [_resolve(r, by_key) for r in rows]


def get_type(conn: psycopg.Connection, key: str | None) -> dict[str, Any]:
    types = {t["key"]: t for t in all_types(conn)}
    return types.get(key or "") or types["concept"]


def type_key(name: str) -> str:
    return slugify(name).replace("-", "_")[:40] or "type"


def save_proposed_type(conn: psycopg.Connection, spec: dict[str, Any]) -> str | None:
    """A type the organiser proposes. It must extend an existing type; an existing key is reused as it is (types are
    saved once, and the owner's edits win). Returns the key, or None when the spec is unusable."""
    name = (spec.get("name") or "").strip()
    extends = (spec.get("extends") or "").strip()
    if not name:
        return None
    key = type_key(spec.get("key") or name)
    if conn.execute("SELECT 1 FROM page_type WHERE key = %s", (key,)).fetchone():
        return key
    base = conn.execute("SELECT key FROM page_type WHERE key = %s", (extends,)).fetchone()
    if base is None:
        return None
    parent = get_type(conn, base["key"])
    blocks = list(parent["blocks"])
    example = (spec.get("example") or "").strip()
    if example in EXAMPLES:  # the type's own kind of example replaces the inherited one
        blocks = [b for b in blocks if b not in EXAMPLES]
        blocks.insert(1 if "idea" in blocks else 0, example)
    fields = [f.strip()[:40] for f in spec.get("infobox") or [] if isinstance(f, str) and f.strip()][:10]
    sections = [s.strip()[:80] for s in spec.get("sections") or [] if isinstance(s, str) and s.strip()][:12]
    conn.execute(
        """INSERT INTO page_type (key, name, extends, purpose, infobox, sections, blocks)
           VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (key) DO NOTHING""",
        (key, name[:60], base["key"], (spec.get("purpose") or "")[:300], Jsonb(fields or parent["infobox"]),
         Jsonb(sections or parent["sections"]), Jsonb(blocks)))
    audit(conn, "organiser", "page_type.proposed", "page_type", key, extends=base["key"])
    return key


def update_type(conn: psycopg.Connection, key: str, *, name: str | None = None, purpose: str | None = None,
                infobox: list[str] | None = None, sections: list[str] | None = None,
                blocks: list[str] | None = None, actor: str = "owner") -> None:
    t = conn.execute("SELECT * FROM page_type WHERE key = %s", (key,)).fetchone()
    if t is None:
        raise GateError("page type not found")
    if blocks is not None and any(b not in BLOCKS for b in blocks):
        raise GateError("unknown learning block")
    conn.execute(
        """UPDATE page_type SET name = coalesce(%s, name), purpose = coalesce(%s, purpose),
               infobox = coalesce(%s, infobox), sections = coalesce(%s, sections), blocks = coalesce(%s, blocks),
               edited_by_owner = true, updated_at = now() WHERE key = %s""",
        (name and name.strip()[:60], purpose, Jsonb(infobox) if infobox is not None else None,
         Jsonb(sections) if sections is not None else None, Jsonb(blocks) if blocks is not None else None, key))
    audit(conn, actor, "page_type.edited", "page_type", key)


def merge_types(conn: psycopg.Connection, from_key: str, into_key: str, actor: str = "owner") -> int:
    """Every page of ``from_key`` takes ``into_key``; the merged type is removed unless it is built in."""
    if from_key == into_key:
        raise GateError("choose two different types")
    src = conn.execute("SELECT builtin FROM page_type WHERE key = %s", (from_key,)).fetchone()
    if src is None or not conn.execute("SELECT 1 FROM page_type WHERE key = %s", (into_key,)).fetchone():
        raise GateError("page type not found")
    if src["builtin"]:
        raise GateError("a built-in type can't be merged away; merge the other type into it instead")
    with conn.transaction():
        n = conn.execute("UPDATE topic SET type_key = %s WHERE type_key = %s", (into_key, from_key)).rowcount
        conn.execute("UPDATE page_type SET extends = %s WHERE extends = %s", (into_key, from_key))
        conn.execute("DELETE FROM page_type WHERE key = %s", (from_key,))
    audit(conn, actor, "page_type.merged", "page_type", from_key, into=into_key, pages=n)
    return n


def types_view(conn: psycopg.Connection) -> list[dict[str, Any]]:
    """Each type with its pages (live first), for the Page types view."""
    pages: dict[str, list[dict[str, Any]]] = {}
    for r in conn.execute("""SELECT id, title, type_key, status FROM topic WHERE type_key IS NOT NULL
                             AND kind = 'topic' AND status <> 'redirect' ORDER BY status = 'draft', title"""):
        pages.setdefault(r["type_key"], []).append(r)
    return [{**t, "pages": pages.get(t["key"], [])} for t in all_types(conn)]


# --------------------------------------------------------------------------- pages

def statuses(scope: str) -> list[str]:
    return ["draft"] if scope == "draft" else ["live"]


def unique_slug(conn: psycopg.Connection, title: str, exclude: Any = None) -> str:
    base = slugify(title)
    slug, i = base, 2
    while conn.execute("""SELECT 1 FROM topic WHERE slug = %s AND type_key IS NOT NULL AND status <> 'redirect'
                          AND id IS DISTINCT FROM %s""", (slug, exclude)).fetchone():
        slug, i = f"{base}-{i}", i + 1
    return slug


def create_page(conn: psycopg.Connection, ws: str, title: str, type_key_: str, *, summary: str = "",
                parent_id: Any = None, headings: list[str] | None = None, status: str = "live",
                actor: str = "organiser", owner: bool = False) -> UUID:
    title = " ".join((title or "").split())[:120]
    if not title:
        raise GateError("a page needs a title")
    t = get_type(conn, type_key_)
    heads = [h for h in (headings if headings is not None else t["sections"]) if h][:15]
    outline = [{"heading": h[:80], "page_id": None} for h in dict.fromkeys(heads)]
    tid = conn.execute(
        """INSERT INTO topic (workspace_id, slug, title, summary, parent_id, type_key, outline, status, edited_by_owner)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
        (ws, unique_slug(conn, title), title, (summary or "")[:400], parent_id, t["key"], Jsonb(outline), status,
         owner)).fetchone()["id"]
    audit(conn, actor, "page.created", "topic", tid, title=title, type=t["key"], status=status)
    return tid


def pages(conn: psycopg.Connection, scope: str = "live", ids: list[Any] | None = None) -> list[dict[str, Any]]:
    q = """SELECT t.*, (SELECT count(*) FROM claim_topic ct WHERE ct.topic_id = t.id) AS n_claims
           FROM topic t WHERE t.kind = 'topic' AND t.type_key IS NOT NULL AND t.status = ANY(%s)"""
    args: list[Any] = [statuses(scope)]
    if ids is not None:
        q += " AND t.id = ANY(%s::uuid[])"
        args.append([str(i) for i in ids])
    return conn.execute(q + " ORDER BY t.created_at, t.id", args).fetchall()


def find_page(conn: psycopg.Connection, ref: str | None, scope: str = "live") -> dict[str, Any] | None:
    """A page by slug or title (case and punctuation ignored), following redirects."""
    ref = (ref or "").strip()
    if not ref:
        return None
    for col, val in (("slug", ref), ("slug", slugify(ref)), ("lower(title)", ref.lower())):
        row = conn.execute(
            f"""SELECT * FROM topic WHERE {col} = %s AND kind = 'topic' AND type_key IS NOT NULL
                AND status = ANY(%s) ORDER BY created_at LIMIT 1""", (val, statuses(scope))).fetchone()
        if row:
            return row
    row = conn.execute(
        """SELECT * FROM topic WHERE slug = %s AND status = 'redirect' AND type_key IS NOT NULL
           ORDER BY created_at DESC LIMIT 1""", (slugify(ref),)).fetchone()
    if row and row["redirect_to"]:
        target = conn.execute("SELECT * FROM topic WHERE id = %s", (resolve(conn, row["id"]),)).fetchone()
        if target and target["status"] in statuses(scope):
            return target
    return None


def resolve(conn: psycopg.Connection, topic_id: Any) -> Any:
    """Where a page lives now: the end of its redirect chain."""
    seen = []
    cur = topic_id
    while cur and len(seen) < 12:
        row = conn.execute("SELECT id, status, redirect_to FROM topic WHERE id = %s", (cur,)).fetchone()
        if row is None:
            return topic_id if not seen else seen[-1]
        seen.append(row["id"])
        if row["status"] != "redirect" or not row["redirect_to"] or row["redirect_to"] in seen:
            return row["id"]
        cur = row["redirect_to"]
    return seen[-1] if seen else topic_id


def outline_of(t: dict[str, Any]) -> list[dict[str, Any]]:
    return [s for s in (t.get("outline") or []) if isinstance(s, dict) and s.get("heading")]


def set_outline(conn: psycopg.Connection, topic_id: Any, outline: list[dict[str, Any]]) -> None:
    seen: set[str] = set()
    clean = []
    for s in outline:
        h = " ".join(str(s.get("heading") or "").split())[:80]
        if h and h.lower() not in seen:
            seen.add(h.lower())
            clean.append({"heading": h, "page_id": str(s["page_id"]) if s.get("page_id") else None})
    conn.execute("UPDATE topic SET outline = %s, updated_at = now() WHERE id = %s", (Jsonb(clean[:20]), topic_id))


def ensure_section(conn: psycopg.Connection, topic_id: Any, heading: str | None, page_id: Any = None) -> str | None:
    """The outline's own spelling of ``heading``, adding the section (at the end) when the page lacks it."""
    heading = " ".join((heading or "").split())[:80]
    if not heading:
        return None
    t = conn.execute("SELECT outline FROM topic WHERE id = %s", (topic_id,)).fetchone()
    out = outline_of(t or {})
    for s in out:
        if s["heading"].lower() == heading.lower():
            if page_id and not s.get("page_id"):
                s["page_id"] = str(page_id)
                set_outline(conn, topic_id, out)
            return s["heading"]
    set_outline(conn, topic_id, [*out, {"heading": heading, "page_id": str(page_id) if page_id else None}])
    return heading


def place(conn: psycopg.Connection, claim_id: Any, topic_id: Any, *, section: str | None = None,
          field: str | None = None, by: str = "agent") -> bool:
    """Put a claim on a page (in a section or fact box field). Owner placements are never changed by the agent."""
    row = conn.execute("SELECT assigned_by FROM claim_topic WHERE claim_id = %s AND topic_id = %s",
                       (claim_id, topic_id)).fetchone()
    if row and row["assigned_by"] == "owner" and by != "owner":
        return False
    section = ensure_section(conn, topic_id, section) if section else None
    t = conn.execute("SELECT type_key FROM topic WHERE id = %s", (topic_id,)).fetchone()
    fields = {f.lower(): f for f in get_type(conn, (t or {}).get("type_key"))["infobox"]}
    field = fields.get((field or "").strip().lower())
    conn.execute(
        """INSERT INTO claim_topic (claim_id, topic_id, assigned_by, section, field) VALUES (%s,%s,%s,%s,%s)
           ON CONFLICT (claim_id, topic_id) DO UPDATE SET section = coalesce(EXCLUDED.section, claim_topic.section),
               field = coalesce(EXCLUDED.field, claim_topic.field),
               assigned_by = CASE WHEN EXCLUDED.assigned_by = 'owner' THEN 'owner' ELSE claim_topic.assigned_by END""",
        (claim_id, topic_id, by, section, field))
    return True


def page_claims(conn: psycopg.Connection, topic_id: Any) -> list[dict[str, Any]]:
    """Current, active claims on a page with their section and field."""
    return conn.execute(
        """SELECT cur.*, ct.section, ct.field, ct.assigned_by, c.workspace_id FROM claim_topic ct
           JOIN claim c ON c.id = ct.claim_id
           JOIN LATERAL (SELECT cv.claim_id, cv.id AS version_id, cv.version, cv.statement, cv.status,
                                cv.confidence, cv.limitations, cv.recorded_at
                         FROM claim_version cv WHERE cv.claim_id = ct.claim_id
                         ORDER BY cv.version DESC LIMIT 1) cur ON true
           WHERE ct.topic_id = %s AND cur.status IN ('provisional', 'reviewed')
           ORDER BY ct.created_at, cur.recorded_at""", (topic_id,)).fetchall()


def active_claims(conn: psycopg.Connection, workspace: str | None = None) -> list[dict[str, Any]]:
    """Every current, active claim (in one subject or all), with the research question it came from."""
    rows = conn.execute(
        """SELECT DISTINCT ON (cv.claim_id) cv.claim_id, cv.id AS version_id, cv.statement, cv.status,
                  cv.limitations, cv.confidence, cv.recorded_at, c.workspace_id,
                  j.id AS run_id, j.title AS run_title, j.prompt AS run_prompt, j.input->>'topic_id' AS run_topic
           FROM claim_version cv JOIN claim c ON c.id = cv.claim_id
           LEFT JOIN claim_version first ON first.claim_id = cv.claim_id AND first.version = 1
           LEFT JOIN finding f ON f.id = first.derived_from_finding_id
           LEFT JOIN research_job j ON j.id = f.job_id
           WHERE (%s::text IS NULL OR c.workspace_id = %s)
           ORDER BY cv.claim_id, cv.version DESC""", (workspace, workspace)).fetchall()
    return sorted([r for r in rows if r["status"] in ("provisional", "reviewed")],
                  key=lambda r: (r["recorded_at"], str(r["claim_id"])))


def unplaced(conn: psycopg.Connection, scope: str = "live") -> list[dict[str, Any]]:
    """Active claims that are on no page of the encyclopedia (in scope)."""
    on = {r["claim_id"] for r in conn.execute(
        """SELECT DISTINCT ct.claim_id FROM claim_topic ct JOIN topic t ON t.id = ct.topic_id
           WHERE t.type_key IS NOT NULL AND t.status = ANY(%s)""", (statuses(scope),))}
    return [c for c in active_claims(conn) if c["claim_id"] not in on]


def excluded(conn: psycopg.Connection) -> set[str]:
    """Owner removals, as "claim_id:topic_id", across subjects."""
    out: set[str] = set()
    for r in conn.execute("SELECT config FROM workspace"):
        out |= set((r["config"] or {}).get("wiki_exclusions") or [])
    return out


# --------------------------------------------------------------------------- moving and redirecting

def move_claims(conn: psycopg.Connection, from_id: Any, to_id: Any, *, claim_ids: list[Any] | None = None,
                section: str | None = None, keep_sections: bool = False) -> int:
    """Move claims (all, or some) from one page to another. Owner placements move too: the owner's choice was the
    subject, which now lives on the other page."""
    rows = conn.execute("SELECT * FROM claim_topic WHERE topic_id = %s", (from_id,)).fetchall()
    want = {str(c) for c in claim_ids} if claim_ids is not None else None
    n = 0
    for r in rows:
        if want is not None and str(r["claim_id"]) not in want:
            continue
        sec = r["section"] if keep_sections else section
        if sec:
            sec = ensure_section(conn, to_id, sec)
        conn.execute(
            """INSERT INTO claim_topic (claim_id, topic_id, assigned_by, section, field) VALUES (%s,%s,%s,%s,%s)
               ON CONFLICT (claim_id, topic_id) DO UPDATE SET section = coalesce(claim_topic.section, EXCLUDED.section)""",
            (r["claim_id"], to_id, r["assigned_by"], sec, r["field"] if keep_sections else None))
        conn.execute("DELETE FROM claim_topic WHERE claim_id = %s AND topic_id = %s", (r["claim_id"], from_id))
        n += 1
    return n


def carry_over(conn: psycopg.Connection, old: Any, new: Any) -> dict[str, int]:
    """What the owner built on a page follows it to its new home: progress, recall questions, skills, subject
    links, flags, categories and see-also links."""
    moved = {}
    moved["progress"] = conn.execute(
        """INSERT INTO topic_progress (topic_id, learned_at) SELECT %s, learned_at FROM topic_progress
           WHERE topic_id = %s ON CONFLICT (topic_id) DO NOTHING""", (new, old)).rowcount
    conn.execute("DELETE FROM topic_progress WHERE topic_id = %s", (old,))
    conn.execute("""DELETE FROM recall_item r WHERE r.topic_id = %s AND EXISTS (
                        SELECT 1 FROM recall_item x WHERE x.topic_id = %s AND x.question = r.question)""", (old, new))
    moved["recall"] = conn.execute("UPDATE recall_item SET topic_id = %s WHERE topic_id = %s", (new, old)).rowcount
    moved["skills"] = conn.execute(
        """INSERT INTO skill_topic (skill_id, topic_id, reason, created_at)
           SELECT skill_id, %s, reason, created_at FROM skill_topic WHERE topic_id = %s ON CONFLICT DO NOTHING""",
        (new, old)).rowcount
    conn.execute("DELETE FROM skill_topic WHERE topic_id = %s", (old,))
    conn.execute("""INSERT INTO subject_page (workspace_id, topic_id, role, position)
                    SELECT workspace_id, %s, role, position FROM subject_page WHERE topic_id = %s
                    ON CONFLICT (workspace_id, topic_id) DO NOTHING""", (new, old))
    conn.execute("DELETE FROM subject_page WHERE topic_id = %s", (old,))
    conn.execute("UPDATE claim_flag SET topic_id = %s WHERE topic_id = %s", (new, old))
    conn.execute("INSERT INTO topic_category SELECT %s, category FROM topic_category WHERE topic_id = %s "
                 "ON CONFLICT DO NOTHING", (new, old))
    for a, b in (("from_id", "to_id"), ("to_id", "from_id")):
        conn.execute(f"""INSERT INTO topic_link (from_id, to_id, kind, added_by)
                         SELECT CASE WHEN from_id = %(o)s THEN %(n)s ELSE from_id END,
                                CASE WHEN to_id = %(o)s THEN %(n)s ELSE to_id END, kind, added_by
                         FROM topic_link WHERE {a} = %(o)s AND {b} <> %(n)s ON CONFLICT DO NOTHING""",
                     {"o": old, "n": new})
    conn.execute("DELETE FROM topic_link WHERE from_id = %s OR to_id = %s", (old, old))
    return moved


def redirect(conn: psycopg.Connection, old: Any, new: Any, reason: str, *, actor: str = "organiser",
             move: bool = True, section: str | None = None) -> None:
    """``old`` becomes a redirect to ``new``. Its claims (unless ``move`` is False), its children, outline
    references and everything the owner built on it move along. Nothing is deleted."""
    if str(old) == str(new):
        return
    if move:
        move_claims(conn, old, new, section=section, keep_sections=section is None)
    carry_over(conn, old, new)
    conn.execute("UPDATE topic SET parent_id = %s WHERE parent_id = %s AND id <> %s", (new, old, new))
    for t in conn.execute("SELECT id, outline FROM topic WHERE outline @> %s", (Jsonb([{"page_id": str(old)}]),)):
        set_outline(conn, t["id"], [{**s, "page_id": str(new) if s.get("page_id") == str(old) else s.get("page_id")}
                                    for s in outline_of(t)])
    conn.execute("""UPDATE topic SET status = 'redirect', redirect_to = %s, redirect_reason = %s, updated_at = now()
                    WHERE id = %s""", (new, reason[:300], old))
    conn.execute("UPDATE topic_article SET status = 'superseded' WHERE topic_id = %s AND status = 'current'", (old,))
    audit(conn, actor, "page.redirected", "topic", old, to=str(new), reason=reason)


# --------------------------------------------------------------------------- candidates

_page_vecs: dict[str, list[float]] = {}


def page_text(t: dict[str, Any]) -> str:
    heads = "; ".join(s["heading"] for s in outline_of(t))
    return f"{t['title']}: {t.get('summary') or ''}" + (f" Sections: {heads}" if heads else "")


def _vecs(texts: list[str]) -> list[list[float]]:
    from intelligence.services import search
    emb = search.embedder()
    keys = [hashlib.sha256(f"{emb.name}\n{t}".encode()).hexdigest() for t in texts]
    todo = [(k, t) for k, t in zip(keys, texts) if k not in _page_vecs]
    if todo:
        for (k, _), v in zip(todo, emb.documents([t for _, t in todo])):
            _page_vecs[k] = v
    return [_page_vecs[k] for k in keys]


def candidates(conn: psycopg.Connection, texts: list[str], scope: str = "live", k: int = 6) -> list[list[UUID]]:
    """For each text, the pages it most likely belongs on, across the whole encyclopedia: by meaning (embeddings of
    the page's title, summary and sections against the text) plus pages whose title the text mentions."""
    ps = pages(conn, scope)
    if not ps or not texts:
        return [[] for _ in texts]
    from intelligence.services import search
    emb = search.embedder()
    pv = _vecs([page_text(p) for p in ps])
    out: list[list[UUID]] = []
    for text in texts:
        q = emb.query(text)
        scored = sorted(((sum(a * b for a, b in zip(q, v)), p["id"]) for p, v in zip(ps, pv)), key=lambda x: -x[0])
        ids = [pid for _, pid in scored[:k]]
        low = text.lower()
        for p in ps:  # a page named in the text is always a candidate ("Domaine Tissot", "vin jaune")
            title = p["title"].lower()
            if len(title) >= 4 and re.search(rf"\b{re.escape(title)}\b", low) and p["id"] not in ids:
                ids.append(p["id"])
        out.append(ids[:k + 3])
    return out


# --------------------------------------------------------------------------- views for prompts and pages

def tree_line(conn: psycopg.Connection, t: dict[str, Any], scope: str = "live") -> str:
    """Where a page sits: its ancestors, top first."""
    names = []
    up = t.get("parent_id")
    while up and len(names) < LEVELS:
        p = conn.execute("SELECT title, parent_id FROM topic WHERE id = %s", (up,)).fetchone()
        if p is None:
            break
        names.insert(0, p["title"])
        up = p["parent_id"]
    return " › ".join(names)


def describe(conn: psycopg.Connection, t: dict[str, Any], *, claims: dict[str, str] | None = None,
             claim_chars: int = 160, max_claims: int = 40, scope: str = "live") -> list[str]:
    """A page as the organiser sees it: type, place in the tree, fact box and sections, optionally with its claims
    (``claims`` maps claim ids to refs; claims without a ref are counted)."""
    ty = get_type(conn, t["type_key"])
    up = tree_line(conn, t, scope)
    lines = [f"[{t['slug']}] {t['title']} ({ty['name']}){' OWNER' if t['edited_by_owner'] else ''}"
             + (f" — under {up}" if up else " — top level") + (f": {t['summary']}" if t.get("summary") else "")]
    sub = {str(r["id"]): r for r in conn.execute(
        "SELECT id, slug, title FROM topic WHERE id = ANY(%s::uuid[])",
        ([s["page_id"] for s in outline_of(t) if s.get("page_id")],))}
    if claims is None:
        heads = [s["heading"] + (f" (→ main article [{sub[s['page_id']]['slug']}])" if s.get("page_id") in sub else "")
                 for s in outline_of(t)]
        if heads:
            lines.append("  sections: " + "; ".join(heads))
        if ty["infobox"]:
            lines.append("  fact box: " + ", ".join(ty["infobox"]))
        return lines
    rows = page_claims(conn, t["id"])
    by_sec: dict[str, list[dict[str, Any]]] = {}
    for c in rows:
        key = f"field:{c['field']}" if c["field"] and not c["section"] else (c["section"] or "")
        by_sec.setdefault(key, []).append(c)
    shown = 0
    order = ([f"field:{f}" for f in ty["infobox"]] + [s["heading"] for s in outline_of(t)] + [""]
             + [k for k in by_sec if k not in {s["heading"] for s in outline_of(t)} and not k.startswith("field:")])
    for key in dict.fromkeys(order):
        cs = by_sec.get(key, [])
        if key.startswith("field:"):
            if cs:
                lines.append(f"  fact box {key[6:]}: " + ", ".join(claims.get(str(c["claim_id"]), "?") for c in cs))
            continue
        sec = next((s for s in outline_of(t) if s["heading"] == key), None)
        if key or cs:
            main = f" (→ main article [{sub[sec['page_id']]['slug']}])" if sec and sec.get("page_id") in sub else ""
            lines.append(f"  § {key or '(no section)'}{main}: {len(cs)} claims")
        for c in cs:
            ref = claims.get(str(c["claim_id"]))
            if ref and shown < max_claims:
                lines.append(f"    - {ref}: {' '.join(c['statement'].split())[:claim_chars]}")
                shown += 1
    if len(rows) > shown:
        lines.append(f"    ({len(rows) - shown} more claims not shown)")
    return lines


def family(conn: psycopg.Connection, ids: list[Any], scope: str = "live", limit: int = 24) -> list[dict[str, Any]]:
    """The pages and their neighbours: parent, siblings and children, so the shape step sees each page in context."""
    want: list[str] = []

    def add(x: Any) -> None:
        if x and str(x) not in want:
            want.append(str(x))
    rows = {str(p["id"]): p for p in pages(conn, scope)}
    kids: dict[str, list[str]] = {}
    for p in rows.values():
        if p["parent_id"]:
            kids.setdefault(str(p["parent_id"]), []).append(str(p["id"]))
    for i in ids:
        add(i)
    for i in ids:
        p = rows.get(str(i))
        if not p:
            continue
        if p["parent_id"] and str(p["parent_id"]) in rows:
            add(p["parent_id"])
            for s in kids.get(str(p["parent_id"]), []):
                add(s)
        for c in kids.get(str(i), []):
            add(c)
    return [rows[x] for x in want if x in rows][:limit]


def fits_under(conn: psycopg.Connection, page_id: Any, parent_id: Any, extra: int = 0) -> bool:
    """Whether a page, with everything under it, can go under ``parent_id`` (None: the top) with ``extra`` new
    pages in between: no circle, and no page deeper than LEVELS. A move that fails this would be undone by tidy,
    which flattens the tree, so it is refused instead."""
    depth = -1
    if parent_id is not None:
        up = conn.execute(
            """WITH RECURSIVE a AS (SELECT id, parent_id, 0 AS d FROM topic WHERE id = %s
                 UNION ALL SELECT t.id, t.parent_id, a.d + 1 FROM topic t JOIN a ON t.id = a.parent_id
                 WHERE a.d < 20)
               SELECT array_agg(id) AS ids, max(d) AS d FROM a""", (parent_id,)).fetchone()
        if not up["ids"] or str(page_id) in {str(i) for i in up["ids"]}:
            return False
        depth = up["d"]
    below = conn.execute(
        """WITH RECURSIVE b AS (SELECT id, 0 AS d FROM topic WHERE id = %s
             UNION ALL SELECT t.id, b.d + 1 FROM topic t JOIN b ON t.parent_id = b.id
             WHERE b.d < 20 AND t.kind = 'topic' AND t.status <> 'redirect')
           SELECT max(d) AS d FROM b""", (page_id,)).fetchone()["d"] or 0
    return depth + 1 + extra + below <= LEVELS - 1


def unlink_section(conn: psycopg.Connection, topic_id: Any, page_id: Any) -> None:
    """A subpage left ``topic_id``: its section stops pointing at it, and goes when no claim of the page uses it."""
    t = conn.execute("SELECT outline FROM topic WHERE id = %s", (topic_id,)).fetchone()
    out = outline_of(t or {})
    if not any(s.get("page_id") == str(page_id) for s in out):
        return
    used = {r["section"].lower() for r in conn.execute(
        "SELECT DISTINCT section FROM claim_topic WHERE topic_id = %s AND section IS NOT NULL", (topic_id,))}
    set_outline(conn, topic_id, [
        {**s, "page_id": None} if s.get("page_id") == str(page_id) else s for s in out
        if s.get("page_id") != str(page_id) or s["heading"].lower() in used])


def tidy(conn: psycopg.Connection, scope: str = "live") -> None:
    """Keep the tree sound: no circles, parents in the same scope, at most LEVELS deep."""
    rows = {r["id"]: r for r in pages(conn, scope)}
    up = {k: r["parent_id"] if r["parent_id"] in rows else None for k, r in rows.items()}

    def above(k: Any) -> list[Any]:
        chain: list[Any] = []
        while (k := up.get(k)) is not None and k not in chain:
            chain.append(k)
        return chain
    for k in list(up):
        if k in above(k):
            up[k] = None
    for k in up:
        while len(above(k)) > LEVELS - 1:
            up[k] = up[up[k]]
    for k, p in up.items():
        if p != rows[k]["parent_id"]:
            conn.execute("UPDATE topic SET parent_id = %s WHERE id = %s", (p, k))
    # outline references to pages that left the scope are dropped (their sections stay)
    live = {str(k) for k in rows}
    for k, r in rows.items():
        out = outline_of(r)
        if any(s.get("page_id") and s["page_id"] not in live for s in out):
            set_outline(conn, k, [{**s, "page_id": s.get("page_id") if s.get("page_id") in live else None}
                                  for s in out])


# --------------------------------------------------------------------------- subjects as entry points

def subject_pages(conn: psycopg.Connection, ws: str, scope: str = "live") -> list[dict[str, Any]]:
    """The pages a subject reads: those holding its claims, its main pages, and the pages above them."""
    st = statuses(scope)
    ids = {r["id"] for r in conn.execute(
        """SELECT DISTINCT t.id FROM topic t JOIN claim_topic ct ON ct.topic_id = t.id JOIN claim c ON c.id = ct.claim_id
           WHERE c.workspace_id = %s AND t.type_key IS NOT NULL AND t.status = ANY(%s)""", (ws, st))}
    ids |= {r["topic_id"] for r in conn.execute(
        """SELECT sp.topic_id FROM subject_page sp JOIN topic t ON t.id = sp.topic_id
           WHERE sp.workspace_id = %s AND t.status = ANY(%s)""", (ws, st))}
    rows = {r["id"]: r for r in pages(conn, scope)}
    for k in list(ids):
        up = rows.get(k, {}).get("parent_id")
        while up and up in rows and up not in ids:
            ids.add(up)
            up = rows[up]["parent_id"]
    return [rows[k] for k in rows if k in ids]


def set_subject_main(conn: psycopg.Connection, ws: str, topic_id: Any, position: int = 0) -> None:
    conn.execute("""INSERT INTO subject_page (workspace_id, topic_id, role, position) VALUES (%s,%s,'main',%s)
                    ON CONFLICT (workspace_id, topic_id) DO UPDATE SET role = 'main'""", (ws, topic_id, position))
