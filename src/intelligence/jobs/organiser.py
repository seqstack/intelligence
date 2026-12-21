"""The organiser: seed, place, shape. It keeps the encyclopedia organised the way Wikipedia would be.

* seed: a research question that opens a subject the encyclopedia doesn't cover gets its page drafted from the
  question, with a type and an outline. Later research extends it.
* place: new claims arrive in batches. Each claim sees the pages it most likely belongs on (found across the whole
  encyclopedia) and goes into a section or fact box field of one of them, also onto a second page that summarises
  its subject when that helps, or onto a new page when the subject deserves one. A claim is never forced onto a
  page that doesn't fit.
* shape: the pages that changed, seen with their neighbours, are checked against the Wikipedia questions: is a
  section now a subject of its own (spin out), does a page cover two subjects (split), is a page not a subject of
  its own (merge), do pages lack a broader page above them, are two pages the same subject, is a page named after a
  source. Pages are never sized by claim counts.
* top: shape sees one branch at a time, so the top level is also looked at as a whole: top-level pages that belong
  under a broader page ("Jura wine" and "Wine tasting" under "Wine") go there.

Owner choices bind: owner-edited pages keep their title, summary and place; owner placements and removals stay.
Every step works in a scope: "live" for the encyclopedia in use, "draft" while a rebuild builds the new one.
"""

from __future__ import annotations

from typing import Any

from intelligence.jobs.context import JobContext, S, SA, obj, structured_profile
from intelligence.services import encyclopedia as enc
from intelligence.services import wiki as wiki_svc

_ARR = lambda item: {"type": "array", "items": item}  # noqa: E731
PLACE_BATCH = 24
SHAPE_PAGES = 14
SHAPE_ROUNDS = 3

TYPE_SPEC = obj({"name": S, "extends": S, "purpose": S, "infobox": SA, "sections": SA,
                 "example": {"type": "string", "enum": ["", *enc.EXAMPLES]}})

WIKIPEDIA_RULES = """How this encyclopedia is organised (the way Wikipedia is):
- A page exists for a subject a reader would look up by name: a place, an organisation, a person, a product, a
  method, a concept, an event, a dispute, or a broad overview. Facts nobody would look up separately are a section
  of the page they belong to, not a page. Never create, split or merge a page because of how many claims it has.
- A study, article, book or dataset is evidence on the page of the subject it informs, not a page of its own,
  unless it is a landmark people look up by name (the Human Genome Project, AMP v. Myriad).
- Name pages the way Wikipedia titles them: "Vin jaune", "Domaine Tissot", "Whole-genome shotgun sequencing",
  "Opened wine preservation". Never a sentence, a question, or the name of a study or research run.
- One subject, one page. Pages are shared by every subject area: a page on vin jaune serves Jura research and wine
  tasting research alike, so reuse a page wherever its subject comes up.
- A page has one place in the tree (its parent) and can be listed in more categories and linked by see-also.
- Summary style: a parent page keeps a section summarising each subpage ("Main article: X")."""

TYPES_HELP = """Page types (key: name, what for; fact box fields; default sections). Use the closest one. Where a
type fits only loosely and pages of the kind will recur (wineries, grape varieties, sequencing platforms), propose
a new type in new_types that extends a built-in one; give it its own fact box fields and sections, and the example
that suits it (example:worked for methods, example:case for concepts and events, example:try for hands-on subjects
such as a wine style or grape, example:compare for things compared side by side such as wineries, regions,
products). A proposed type is saved and reused, so all pages of that kind look alike."""


def types_text(conn: Any) -> str:
    lines = []
    for t in enc.all_types(conn):
        lines.append(f"- {t['key']}: {t['name']}" + (f" (extends {t['extends']})" if t["extends"] else "")
                     + f", {t['purpose']}" + (f"; fact box: {', '.join(t['infobox'])}" if t["infobox"] else "")
                     + (f"; sections: {', '.join(t['sections'])}" if t["sections"] else ""))
    return "\n".join(lines)


def _new_types(conn: Any, specs: list[dict[str, Any]]) -> dict[str, str]:
    """Save proposed types; map the names and keys the model used to the saved keys."""
    out: dict[str, str] = {}
    for spec in specs or []:
        key = enc.save_proposed_type(conn, spec)
        if key:
            out[(spec.get("name") or "").strip().lower()] = key
            out[enc.type_key(spec.get("name") or "")] = key
    return out


def _type_of(conn: Any, given: str, aliases: dict[str, str], fallback: str = "concept") -> str:
    g = (given or "").strip()
    if g.lower() in aliases:
        return aliases[g.lower()]
    known = {t["key"]: t["key"] for t in enc.all_types(conn)} | {t["name"].lower(): t["key"] for t in enc.all_types(conn)}
    return known.get(g) or known.get(g.lower()) or known.get(enc.type_key(g)) or fallback


def _page(conn: Any, ref: str, scope: str, made: dict[str, Any]) -> dict[str, Any] | None:
    """A page the model named: one made in this step (by title), or an existing one."""
    key = (ref or "").strip().lower()
    if key in made:
        return made[key]
    return enc.find_page(conn, ref, scope)


def _make_page(conn: Any, ws: str, spec: dict[str, Any], scope: str, made: dict[str, Any], aliases: dict[str, str],
               parent_ref: str = "") -> dict[str, Any] | None:
    title = " ".join((spec.get("title") or "").split())
    if not title:
        return None
    existing = _page(conn, title, scope, made)
    if existing:
        made[title.lower()] = existing
        return existing
    parent = _page(conn, parent_ref or spec.get("parent") or "", scope, made)
    headings = spec.get("sections") if spec.get("sections") else None
    tid = enc.create_page(conn, ws, title, _type_of(conn, spec.get("type") or "", aliases),
                          summary=spec.get("summary") or "", parent_id=parent["id"] if parent else None,
                          headings=headings, status="draft" if scope == "draft" else "live")
    row = conn.execute("SELECT * FROM topic WHERE id = %s", (tid,)).fetchone()
    made[title.lower()] = row
    made[row["slug"]] = row
    return row


# --------------------------------------------------------------------------- seed

SEED_SCHEMA = obj({
    "covered_by": SA,
    "pages": _ARR(obj({"title": S, "type": S, "parent": S, "summary": S, "sections": SA, "main": {"type": "boolean"}})),
    "new_types": _ARR(TYPE_SPEC),
})

SEED_PROMPT = """You are the organiser of a personal encyclopedia. A research question has been asked in the subject
area "{subject}". Before its findings are placed, decide which pages the question needs.

{rules}

{types_help}
{types}

Research question:
{question}

Pages already in the encyclopedia that may cover it (slug, title, type, place, sections):
{pages}

Return:
- covered_by: slugs of existing pages that already are the main pages for this question ([] if none).
- pages: the pages the question opens that don't exist yet, usually one main page and, only when the question
  clearly asks about distinct subjects of their own, a few pages under it. For each: title (Wikipedia-style),
  type (a key from the list, or the name of a type in new_types), parent (slug or title of an existing page, or of
  another page in this list, or "" for the top level), summary (one sentence: what the page covers), sections (the
  outline: section headings in reading order, starting from the type's defaults and adapted to the subject; a
  section that will summarise a subpage takes the subpage's title), main (true for the page this subject area
  should open on). Return [] when existing pages already cover the question.
- new_types: types proposed for these pages, or []."""


async def seed(ctx: JobContext, question: str, ws: str, scope: str) -> dict[str, Any]:
    conn = ctx.conn
    subject = conn.execute("SELECT name FROM workspace WHERE id = %s", (ws,)).fetchone()
    cands = enc.candidates(conn, [question], scope, k=12)[0]
    shown = enc.pages(conn, scope, cands)
    text = "\n".join(line for p in shown for line in enc.describe(conn, p, scope=scope)) or "(none yet)"
    o = await ctx.session(
        SEED_PROMPT.format(subject=(subject or {}).get("name", ws), rules=WIKIPEDIA_RULES, types_help=TYPES_HELP,
                           types=types_text(conn), question=question.strip()[:3000], pages=text),
        structured_profile("organise_seed", SEED_SCHEMA, max_turns=3, budget=1.0))
    ctx.ensure(o)
    plan = o.result.structured_output or {}
    with conn.transaction():
        aliases = _new_types(conn, plan.get("new_types") or [])
        made: dict[str, Any] = {}
        created = []
        specs = plan.get("pages") or []
        for _ in range(2):  # a page whose parent comes later in the list is made on the second pass
            for p in specs:
                if (p.get("title") or "").strip().lower() in made:
                    continue
                parent = (p.get("parent") or "").strip()
                if parent and not _page(conn, parent, scope, made) and any(
                        (q.get("title") or "").strip().lower() == parent.lower() for q in specs):
                    continue
                before = len(made)
                row = _make_page(conn, ws, p, scope, made, aliases)
                if row and len(made) > before:
                    created.append(row)
                    if p.get("main"):
                        enc.set_subject_main(conn, ws, row["id"])
        for ref in plan.get("covered_by") or []:
            row = enc.find_page(conn, ref, scope)
            if row:
                enc.set_subject_main(conn, ws, row["id"])
        enc.tidy(conn, scope)
    return {"created": [r["title"] for r in created], "covered_by": plan.get("covered_by") or []}


# --------------------------------------------------------------------------- place

PLACE_SCHEMA = obj({
    "placements": _ARR(obj({
        "claim": S, "page": S, "section": S, "field": S,
        "also": _ARR(obj({"page": S, "section": S})),
    })),
    "new_pages": _ARR(obj({"title": S, "type": S, "parent": S, "summary": S, "sections": SA, "reason": S})),
    "new_types": _ARR(TYPE_SPEC),
})

PLACE_PROMPT = """You are the organiser of a personal encyclopedia. Place each new claim on the page where a reader
would look for it.

{rules}

{types_help}
{types}

Candidate pages (found across the whole encyclopedia by meaning and title). Each shows its type, place in the tree,
sections and fact box fields:
{pages}

Claims to place (ref: statement; the research question it came from is given for context):
{claims}

For every claim return one placement:
- page: the slug of the page whose subject the claim is about. Usually a section of an existing page.
- section: a heading from that page's sections, or a new heading when no section fits (it is added to the outline).
- field: a fact box field of that page's type when the claim gives that field's value (founding date, location,
  maker, price…), else "". A claim can fill a field and sit in a section.
- also: a second page that summarises this subject, when the claim belongs in its summary too (e.g. a key fact of
  a winery in the "Producers" section of its region's page); usually [].
When no candidate page is about the claim's subject and the subject deserves a page of its own, put the page in
new_pages (title, type, parent: slug or title of an existing or new page or "", summary, sections, reason) and use
its title as the placement's page. Several claims can share one new page. Never put a claim on a page it doesn't
belong on just because that page exists, and never make a page for one study or source.
A claim framed around its source ("Goode reports that in Coates's study…") belongs on the page of the subject it is
about (the wines, the method), not on a page for the study."""


async def place(ctx: JobContext, claims: list[dict[str, Any]], scope: str, *, label: str = "") -> dict[str, Any]:
    """Place claims in batches. Pages created by one batch are candidates for the next."""
    conn = ctx.conn
    removed = enc.excluded(conn)
    tally = {"placed": 0, "also": 0, "new_pages": 0, "left": 0, "batches": 0}
    for i in range(0, len(claims), PLACE_BATCH):
        batch = claims[i:i + PLACE_BATCH]
        refs = {f"c{j + 1}": c for j, c in enumerate(batch)}
        cand_ids: list[Any] = []
        for c in batch:  # research started from a page's "Not yet checked" belongs on that page first
            if c.get("run_topic"):
                home = enc.resolve(conn, c["run_topic"])
                gap = conn.execute("SELECT parent_id FROM topic WHERE id = %s AND kind = 'gap'", (home,)).fetchone()
                if gap:  # research for a gap belongs under the page the gap sits under
                    home = gap["parent_id"]
                if home and home not in cand_ids and enc.pages(conn, scope, [home]):
                    cand_ids.append(home)
        for ids in enc.candidates(conn, [c["statement"] for c in batch], scope, k=5):
            cand_ids += [x for x in ids if x not in cand_ids]
        shown = enc.pages(conn, scope, cand_ids[:40])
        text = "\n".join(line for p in shown for line in enc.describe(conn, p, scope=scope)) or "(no pages yet)"
        claim_lines = []
        for r, c in refs.items():
            q = " ".join((c.get("run_title") or "").split())[:160]
            claim_lines.append(f"- {r}: {' '.join(c['statement'].split())[:500]}" + (f"  [question: {q}]" if q else ""))
        ctx.note("organise.place", batch=tally["batches"] + 1, claims=len(batch), candidates=len(shown), label=label)
        o = await ctx.session(
            PLACE_PROMPT.format(rules=WIKIPEDIA_RULES, types_help=TYPES_HELP, types=types_text(conn), pages=text,
                                claims="\n".join(claim_lines)),
            structured_profile("organise_place", PLACE_SCHEMA, max_turns=3, budget=1.5))
        ctx.ensure(o)
        plan = o.result.structured_output or {}
        with conn.transaction():
            aliases = _new_types(conn, plan.get("new_types") or [])
            made: dict[str, Any] = {}
            specs = {(p.get("title") or "").strip().lower(): p for p in plan.get("new_pages") or []}

            def target(ref: str) -> dict[str, Any] | None:
                row = _page(conn, ref, scope, made)
                if row is None and (ref or "").strip().lower() in specs:
                    spec = specs[ref.strip().lower()]
                    parent = spec.get("parent") or ""
                    if parent.strip().lower() in specs and not _page(conn, parent, scope, made):
                        target(parent)
                    before = len(made)
                    row = _make_page(conn, c_ws, spec, scope, made, aliases)
                    if row and len(made) > before:
                        tally["new_pages"] += 1
                return row
            done = set()
            for pl in plan.get("placements") or []:
                c = refs.get((pl.get("claim") or "").strip())
                if c is None or c["claim_id"] in done:
                    continue
                c_ws = c["workspace_id"]
                row = target(pl.get("page") or "")
                if row is None or f"{c['claim_id']}:{row['id']}" in removed:
                    continue
                if enc.place(conn, c["claim_id"], row["id"], section=pl.get("section"), field=pl.get("field")):
                    done.add(c["claim_id"])
                    tally["placed"] += 1
                for extra in pl.get("also") or []:
                    other = _page(conn, extra.get("page") or "", scope, made)
                    if other and other["id"] != row["id"] and f"{c['claim_id']}:{other['id']}" not in removed:
                        tally["also"] += enc.place(conn, c["claim_id"], other["id"], section=extra.get("section"))
            tally["left"] += len(batch) - len(done)
            enc.tidy(conn, scope)
        tally["batches"] += 1
    return tally


# --------------------------------------------------------------------------- shape

SHAPE_SCHEMA = obj({
    "spin_out": _ARR(obj({"page": S, "section": S, "title": S, "type": S, "summary": S, "reason": S})),
    "split": _ARR(obj({"page": S, "reason": S, "parts": _ARR(obj({
        "title": S, "type": S, "summary": S, "sections": SA, "claims": SA}))})),
    "merge": _ARR(obj({"page": S, "into": S, "section": S, "reason": S})),
    "duplicates": _ARR(obj({"pages": SA, "keep": S, "reason": S})),
    "broader": _ARR(obj({"title": S, "type": S, "summary": S, "parent": S, "children": SA, "reason": S})),
    "rename": _ARR(obj({"page": S, "title": S, "reason": S})),
    "retype": _ARR(obj({"page": S, "type": S})),
    "move": _ARR(obj({"page": S, "parent": S})),
    "sections": _ARR(obj({"page": S, "headings": SA})),
    "see_also": _ARR(obj({"page": S, "pages": SA})),
    "categories": _ARR(obj({"page": S, "categories": SA})),
    "gaps": _ARR(obj({"title": S, "reason": S, "page": S})),
    "filled_gaps": SA,
    "new_types": _ARR(TYPE_SPEC),
})

SHAPE_PROMPT = """You are the organiser of a personal encyclopedia. These pages changed (marked CHANGED) and are shown
with their neighbours, their sections and their claims. Check them the way a Wikipedia editor would, and return
only the changes that are clearly needed; return empty lists when the pages are fine.

{rules}

{types_help}
{types}

The questions to ask:
- spin_out: is a section now a subject a reader would look up on its own (a winery inside a region page, a grape,
  a court case)? It becomes a page under this one; the section stays as its summary ("Main article"). Give page,
  section, title, type, summary.
- split: does a page cover two different subjects? Give the parts, each with title, type, summary, sections and the
  refs of its claims (every claim of the page in exactly one part). The first part keeps the page.
- merge: is a page not a subject of its own, so it belongs as a section of another page? Give page, into, section.
  The page becomes a redirect; nothing is lost.
- duplicates: do two or more pages cover the same subject (e.g. four pages on one company)? Give the pages and the
  one to keep.
- broader: do several pages lack a broader page that should sit above them ("Wine" above "Jura wine" and "Wine
  tasting", even across subject areas)? Give title, type (usually overview), summary, parent ("" or a slug),
  children (slugs).
- rename: is a page named after a source, a study or a run, or not the way Wikipedia would title it? Pages marked
  OWNER keep their names.
- retype: does a page have the wrong type? move: does a page belong under a different parent ("" for the top)?
- sections: the outline a page should have (headings in reading order), when its sections don't fit its claims.
- see_also: pages in other branches a reader of this page would want next.
- categories: short category names a page belongs to ("Wine regions of France", "DNA sequencers").
- gaps: subjects these pages clearly need but no claim covers yet (title, why, and the page they belong to). Known
  gaps are listed below; don't repeat them. filled_gaps: titles of known gaps the claims now cover.
- new_types: types proposed for spin-outs, splits or retyping, or [].
Never act on claim counts alone: a long page about one subject stays one page, and a short page about a real
subject stays a page.

Known gaps:
{gaps}

Pages:
{pages}"""


async def shape(ctx: JobContext, changed: list[Any], scope: str, *, rounds: int = SHAPE_ROUNDS) -> dict[str, Any]:
    """Shape passes over the changed pages and their neighbours, until nothing changes or ``rounds`` run out."""
    conn = ctx.conn
    tally: dict[str, int] = {}
    todo = [str(x) for x in changed]
    for rnd in range(rounds):
        if not todo:
            break
        touched: list[str] = []
        groups = _groups(conn, todo, scope)
        for gi, ids in enumerate(groups):
            ctx.note("organise.shape", round=rnd + 1, group=gi + 1, of=len(groups), pages=len(ids))
            ops = await _shape_group(ctx, ids, set(todo), scope)
            for k, v in ops.pop("tally").items():
                tally[k] = tally.get(k, 0) + v
            touched += [t for t in ops["touched"] if t not in touched]
        todo = touched
    return tally


def _groups(conn: Any, ids: list[str], scope: str) -> list[list[str]]:
    """Changed pages in groups, each with its neighbours, a family kept together."""
    rows = {str(p["id"]): p for p in enc.pages(conn, scope)}

    def root(k: str) -> str:
        seen = 0
        while rows.get(k, {}).get("parent_id") and str(rows[k]["parent_id"]) in rows and seen < 8:
            k, seen = str(rows[k]["parent_id"]), seen + 1
        return k
    by_root: dict[str, list[str]] = {}
    for i in ids:
        if i in rows:
            by_root.setdefault(root(i), []).append(i)
    groups: list[list[str]] = []
    for members in by_root.values():
        for j in range(0, len(members), SHAPE_PAGES // 2):
            groups.append(members[j:j + SHAPE_PAGES // 2])
    return groups


async def _shape_group(ctx: JobContext, ids: list[str], changed: set[str], scope: str) -> dict[str, Any]:
    conn = ctx.conn
    fam = enc.family(conn, ids, scope, limit=SHAPE_PAGES)
    refs: dict[str, str] = {}
    ref_claim: dict[str, Any] = {}
    for p in fam:
        for c in enc.page_claims(conn, p["id"]):
            if str(c["claim_id"]) not in refs:
                r = f"c{len(refs) + 1}"
                refs[str(c["claim_id"])] = r
                ref_claim[r] = c["claim_id"]
    blocks = []
    for p in fam:
        lines = enc.describe(conn, p, claims=refs if str(p["id"]) in changed or len(fam) <= 6 else {},
                             max_claims=45 if str(p["id"]) in changed else 8, scope=scope)
        if str(p["id"]) in changed:
            lines[0] = "CHANGED " + lines[0]
        blocks.append("\n".join(lines))
    ws_of = {str(p["id"]): p["workspace_id"] for p in fam}
    gaps = conn.execute(
        "SELECT title, gap_reason FROM topic WHERE kind = 'gap' AND workspace_id = ANY(%s) ORDER BY created_at",
        (list(set(ws_of.values())),)).fetchall()
    o = await ctx.session(
        SHAPE_PROMPT.format(rules=WIKIPEDIA_RULES, types_help=TYPES_HELP, types=types_text(conn),
                            gaps="\n".join(f"- {g['title']}: {g['gap_reason']}" for g in gaps) or "(none)",
                            pages="\n\n".join(blocks)),
        structured_profile("organise_shape", SHAPE_SCHEMA, max_turns=3, budget=2.0))
    ctx.ensure(o)
    plan = o.result.structured_output or {}
    with conn.transaction():
        result = apply_shape(conn, plan, scope, ref_claim, home=fam[0]["workspace_id"] if fam else ctx.ws)
    return result


# --------------------------------------------------------------------------- the top level

TOP_SCHEMA = obj({
    "areas": _ARR(obj({"title": S, "summary": S, "children": SA, "reason": S})),
    "broader": _ARR(obj({"title": S, "type": S, "summary": S, "parent": S, "children": SA, "reason": S})),
    "move": _ARR(obj({"page": S, "parent": S, "reason": S})),
    "rename": _ARR(obj({"page": S, "title": S, "reason": S})),
})

# Bumped when the prompt changes what a good top level is, so the current shelf gets one look under the new rules.
TOP_VERSION = 2

TOP_PROMPT = """You are the organiser of a personal encyclopedia. Its top-level pages are its chapters: the shelf a
reader browses first. Shape steps only ever see one branch at a time, so the top level fills up with whatever
subjects research happened to start from, at every size: a whole field beside a single experiment. Make the top
level a small set of broad areas of knowledge, all about equally broad, the way Wikipedia's main contents are
organised (History, Geography, Mathematics, Physical sciences, Life sciences, Health and medicine, Food and drink,
Technology, Arts, Society and so on), with every other page filed under the area it belongs to.

{rules}

- areas: a broad area of knowledge at the top level. Give title, summary and children (slugs of top-level pages
  that go directly under it). Name it the way Wikipedia names its main areas. An area may start with a single
  page: areas fill up as research grows. When a top-level page already is such an area ("Mathematics"), use its
  title and it stays at the top. Never a catch-all ("Miscellaneous", "Other", "General", "Topics").
- broader: a page between an area and the pages under it, where a reader would expect one: "Search engine
  optimisation" above "Product structured data", "Wine" above "Jura wine" and "Rioja (wine)". Give title, type
  (usually overview), summary, parent (the title of an area in this plan, or the slug of a page listed) and
  children (slugs of top-level pages). When a suitable page already exists, use its title.
- move: a top-level page belongs under a page that already exists. Give page (a top-level slug) and parent (the
  slug of any page listed, including one under another top-level page, such as a "Winemaking" page for "Wine
  oxidation", or the title of an area in this plan).
- rename: a top-level page named after one aspect of its subject while the pages under it cover the whole subject
  ("History of DNA sequencing" above sequencing methods, platforms and projects) takes the subject's name. Give
  page (a top-level slug) and title.
- After your plan, every top-level page is a broad area. A page narrower than an area goes under one, directly or
  through a broader page.
- The tree is at most {levels} levels deep, an area being level 1. "levels below" says how deep each branch
  already goes; a move that would make it deeper than that is refused.
- Pages marked OWNER stay where they are.
Return empty lists when every top-level page is already a broad area.

Top-level pages:
{pages}"""


def _roots(conn: Any, scope: str) -> list[dict[str, Any]]:
    rows = {p["id"]: p for p in enc.pages(conn, scope)}
    return [p for p in rows.values() if not p["parent_id"] or p["parent_id"] not in rows]


def _last_top(conn: Any) -> list[str] | None:
    """The top level as last looked at under the current rules (None: never, or under older rules)."""
    row = conn.execute(
        """SELECT output->'top'->'roots' AS roots, output->'top'->>'v' AS v FROM research_job
           WHERE kind IN ('wiki_organize', 'wiki_rebuild') AND status = 'completed' AND output ? 'top'
             AND output->'top' ? 'roots'
           ORDER BY finished_at DESC NULLS LAST LIMIT 1""").fetchone()
    if not row or row["roots"] is None or row["v"] != str(TOP_VERSION):
        return None
    return sorted(row["roots"])


async def top(ctx: JobContext, scope: str, *, force: bool = False) -> dict[str, Any]:
    """The top level seen as a whole: top-level pages that belong under a broader page go there. Runs again only
    when the top level changed since the last look, unless forced."""
    conn = ctx.conn
    roots = _roots(conn, scope)
    ids = sorted(str(p["id"]) for p in roots)
    if not roots:
        return {"roots": ids, "tally": {}, "v": TOP_VERSION}
    if not force and _last_top(conn) == ids:
        return {"roots": ids, "tally": {}, "v": TOP_VERSION, "skipped": "the top level hasn't changed since the last look"}
    rows = {p["id"]: p for p in enc.pages(conn, scope)}
    kids: dict[Any, list[dict[str, Any]]] = {}
    for p in rows.values():
        if p["parent_id"] in rows:
            kids.setdefault(p["parent_id"], []).append(p)

    def below(k: Any, d: int = 0) -> int:
        return max([below(x["id"], d + 1) for x in kids.get(k, [])] or [d]) if d < enc.LEVELS + 2 else d

    def count(k: Any) -> int:
        return sum(1 + count(x["id"]) for x in kids.get(k, []))
    blocks = []
    for p in sorted(roots, key=lambda r: r["title"].lower()):
        ty = enc.get_type(conn, p["type_key"])
        line = (f"[{p['slug']}] {p['title']} ({ty['name']}){' OWNER' if p['edited_by_owner'] else ''}"
                + (f": {p['summary']}" if p.get("summary") else ""))
        under = kids.get(p["id"], [])
        if under:
            n, d = count(p["id"]), below(p["id"])
            line += (f"\n  {n} {'page' if n == 1 else 'pages'} under it, {d} {'level' if d == 1 else 'levels'} below;"
                     " directly under it: "
                     + "; ".join(f"[{x['slug']}] {x['title']}" for x in sorted(under, key=lambda r: r["title"])[:15]))
        blocks.append(line)
    ctx.note("organise.top", pages=len(roots))
    o = await ctx.session(
        TOP_PROMPT.format(rules=WIKIPEDIA_RULES, levels=enc.LEVELS, pages="\n".join(blocks)),
        structured_profile("organise_top", TOP_SCHEMA, max_turns=3, budget=1.0))
    ctx.ensure(o)
    plan = o.result.structured_output or {}
    root_ids = {str(p["id"]) for p in roots}

    def is_root(ref: str) -> bool:
        p = enc.find_page(conn, ref, scope)
        return bool(p and str(p["id"]) in root_ids)
    # A group under an area of this plan is made first, at the top, and the area then takes it in, so an area can
    # start out holding only a group. Here an area or group may start with a single page.
    areas = [{**a, "type": "overview", "parent": "",
              "children": [c for c in a.get("children") or [] if is_root(c)]} for a in plan.get("areas") or []]
    by_title = {(a.get("title") or "").strip().lower(): a for a in areas}
    groups = []
    for b in plan.get("broader") or []:
        b = {**b, "children": [c for c in b.get("children") or [] if is_root(c)]}
        area = by_title.get((b.get("parent") or "").strip().lower())
        if area is not None and b["children"]:
            b["parent"] = ""
            area["children"].append((b.get("title") or "").strip())
        groups.append(b)
    plan = {"broader": [{**b, "single": True} for b in groups + areas],
            "move": [m for m in plan.get("move") or [] if (m.get("parent") or "").strip() and is_root(m.get("page") or "")],
            "rename": [r for r in plan.get("rename") or [] if is_root(r.get("page") or "")]}
    with conn.transaction():
        result = apply_shape(conn, plan, scope, {}, home=ctx.ws)
    return {"roots": sorted(str(p["id"]) for p in _roots(conn, scope)), "tally": result["tally"], "v": TOP_VERSION,
            "moves": [{"page": m.get("page"), "parent": m.get("parent"), "reason": m.get("reason", "")}
                      for m in plan["move"]]
            + [{"pages": b["children"], "parent": b.get("title"), "reason": b.get("reason", "")}
               for b in plan["broader"] if b["children"]],
            "renamed": [{"page": r.get("page"), "title": r.get("title"), "reason": r.get("reason", "")}
                        for r in plan["rename"]]}


def apply_shape(conn: Any, plan: dict[str, Any], scope: str, ref_claim: dict[str, Any], home: str) -> dict[str, Any]:
    """Apply a shape plan. Pure DB work, separate from the session for testing."""
    aliases = _new_types(conn, plan.get("new_types") or [])
    made: dict[str, Any] = {}
    tally: dict[str, int] = {}
    touched: list[str] = []

    def bump(k: str, ids: list[Any]) -> None:
        tally[k] = tally.get(k, 0) + 1
        for i in ids:
            if i and str(i) not in touched:
                touched.append(str(i))

    def page(ref: str) -> dict[str, Any] | None:
        row = _page(conn, ref, scope, made)
        return conn.execute("SELECT * FROM topic WHERE id = %s", (row["id"],)).fetchone() if row else None

    for d in plan.get("duplicates") or []:
        keep = page(d.get("keep") or "")
        if keep is None:
            continue
        for ref in d.get("pages") or []:
            p = page(ref)
            if p and p["id"] != keep["id"] and not p["edited_by_owner"]:
                enc.redirect(conn, p["id"], keep["id"], f"same subject as {keep['title']}: {d.get('reason', '')}")
                bump("duplicates", [keep["id"]])
    for m in plan.get("merge") or []:
        p, into = page(m.get("page") or ""), page(m.get("into") or "")
        if p and into and p["id"] != into["id"] and not p["edited_by_owner"]:
            enc.redirect(conn, p["id"], into["id"], f"merged into {into['title']}: {m.get('reason', '')}",
                         section=m.get("section") or p["title"])
            bump("merge", [into["id"]])
    for s in plan.get("spin_out") or []:
        p = page(s.get("page") or "")
        title = (s.get("title") or "").strip()
        if p is None or not title or page(title):
            continue
        heading = enc.ensure_section(conn, p["id"], s.get("section") or title)
        new = enc.create_page(conn, p["workspace_id"], title, _type_of(conn, s.get("type") or "", aliases),
                              summary=s.get("summary") or "", parent_id=p["id"], status=p["status"])
        ids = [r["claim_id"] for r in conn.execute(
            "SELECT claim_id FROM claim_topic WHERE topic_id = %s AND lower(section) = lower(%s)", (p["id"], heading))]
        enc.move_claims(conn, p["id"], new, claim_ids=ids)
        enc.ensure_section(conn, p["id"], heading, page_id=new)
        made[title.lower()] = conn.execute("SELECT * FROM topic WHERE id = %s", (new,)).fetchone()
        bump("spin_out", [p["id"], new])
    for sp in plan.get("split") or []:
        p = page(sp.get("page") or "")
        parts = [x for x in sp.get("parts") or [] if (x.get("title") or "").strip()]
        if p is None or len(parts) < 2 or p["edited_by_owner"]:
            continue
        first, rest = parts[0], parts[1:]
        conn.execute("UPDATE topic SET title = %s, summary = %s, type_key = %s, slug = %s WHERE id = %s",
                     (first["title"].strip()[:120], (first.get("summary") or "")[:400],
                      _type_of(conn, first.get("type") or "", aliases, p["type_key"]),
                      enc.unique_slug(conn, first["title"], exclude=p["id"]), p["id"]))
        if first.get("sections"):
            enc.set_outline(conn, p["id"], [{"heading": h, "page_id": None} for h in first["sections"]])
        ids = [p["id"]]
        for part in rest:
            new = enc.create_page(conn, p["workspace_id"], part["title"], _type_of(conn, part.get("type") or "", aliases),
                                  summary=part.get("summary") or "", parent_id=p["parent_id"],
                                  headings=part.get("sections") or None, status=p["status"])
            enc.move_claims(conn, p["id"], new, claim_ids=[ref_claim[r] for r in part.get("claims") or []
                                                            if r in ref_claim], keep_sections=True)
            ids.append(new)
        bump("split", ids)
    for b in plan.get("broader") or []:
        kids = [k for k in (page(r) for r in b.get("children") or []) if k]
        title = (b.get("title") or "").strip()
        least = 1 if b.get("single") else 2  # the top-level step may start an area or group with one page
        if len(kids) < least or not title:
            continue
        top = page(title)
        if top is None:
            parent = page(b.get("parent") or "")
            common = {k["parent_id"] for k in kids}
            parent_id = parent["id"] if parent else (common.pop() if len(common) == 1 else None)
            kids = [k for k in kids if enc.fits_under(conn, k["id"], parent_id, extra=1)]
            if len(kids) < least:
                continue
            tid = enc.create_page(conn, kids[0]["workspace_id"], title, _type_of(conn, b.get("type") or "overview",
                                                                                 aliases, "overview"),
                                  summary=b.get("summary") or "", parent_id=parent_id,
                                  headings=[k["title"] for k in kids], status=kids[0]["status"])
            top = conn.execute("SELECT * FROM topic WHERE id = %s", (tid,)).fetchone()
            made[title.lower()] = top
            if parent_id:  # summary style: the page it sits under summarises it
                enc.ensure_section(conn, parent_id, top["title"], page_id=tid)
        moved = []
        for k in kids:
            if k["id"] != top["id"] and not k["edited_by_owner"] and k["parent_id"] != top["id"] \
                    and enc.fits_under(conn, k["id"], top["id"]):
                conn.execute("UPDATE topic SET parent_id = %s WHERE id = %s", (top["id"], k["id"]))
                if k["parent_id"]:
                    enc.unlink_section(conn, k["parent_id"], k["id"])
                enc.ensure_section(conn, top["id"], k["title"], page_id=k["id"])
                moved.append(k["id"])
        if moved:
            bump("broader", [top["id"], *moved])
    for r in plan.get("rename") or []:
        p = page(r.get("page") or "")
        title = " ".join((r.get("title") or "").split())[:120]
        if p and title and not p["edited_by_owner"] and title != p["title"] and not page(title):
            conn.execute("UPDATE topic SET title = %s, slug = %s, updated_at = now() WHERE id = %s",
                         (title, enc.unique_slug(conn, title, exclude=p["id"]), p["id"]))
            bump("rename", [p["id"]])
    for r in plan.get("retype") or []:
        p = page(r.get("page") or "")
        if p and not p["edited_by_owner"]:
            key = _type_of(conn, r.get("type") or "", aliases, p["type_key"])
            if key != p["type_key"]:
                conn.execute("UPDATE topic SET type_key = %s WHERE id = %s", (key, p["id"]))
                bump("retype", [p["id"]])
    for mv in plan.get("move") or []:
        p, parent = page(mv.get("page") or ""), page(mv.get("parent") or "")
        if p and not p["edited_by_owner"] and (parent is None or parent["id"] != p["id"]):
            new_parent = parent["id"] if parent else None
            if new_parent != p["parent_id"] and enc.fits_under(conn, p["id"], new_parent):
                conn.execute("UPDATE topic SET parent_id = %s WHERE id = %s", (new_parent, p["id"]))
                if p["parent_id"]:
                    enc.unlink_section(conn, p["parent_id"], p["id"])
                if new_parent:  # summary style: the new parent gets a section for it ("Main article: X")
                    enc.ensure_section(conn, new_parent, p["title"], page_id=p["id"])
                bump("move", [p["id"], *([new_parent] if new_parent else [])])
    for s in plan.get("sections") or []:
        p = page(s.get("page") or "")
        heads = [h for h in s.get("headings") or [] if h.strip()]
        if p and heads:
            keep = {x["heading"].lower(): x for x in enc.outline_of(p)}
            used = {r["section"].lower() for r in conn.execute(
                "SELECT DISTINCT section FROM claim_topic WHERE topic_id = %s AND section IS NOT NULL", (p["id"],))}
            new = [keep.get(h.lower(), {"heading": h, "page_id": None}) for h in heads]
            new += [x for k, x in keep.items() if k in used and k not in {h.lower() for h in heads}]
            enc.set_outline(conn, p["id"], new)
            tally["sections"] = tally.get("sections", 0) + 1
    for s in plan.get("see_also") or []:
        p = page(s.get("page") or "")
        for ref in s.get("pages") or []:
            o = page(ref)
            if p and o and o["id"] != p["id"]:
                tally["see_also"] = tally.get("see_also", 0) + conn.execute(
                    "INSERT INTO topic_link (from_id, to_id) VALUES (%s,%s) ON CONFLICT DO NOTHING",
                    (p["id"], o["id"])).rowcount
    for s in plan.get("categories") or []:
        p = page(s.get("page") or "")
        for cat in s.get("categories") or []:
            cat = " ".join(cat.split())[:80]
            if p and cat:
                conn.execute("INSERT INTO topic_category (topic_id, category) VALUES (%s,%s) ON CONFLICT DO NOTHING",
                             (p["id"], cat))
    for title in plan.get("filled_gaps") or []:
        tally["filled_gaps"] = tally.get("filled_gaps", 0) + conn.execute(
            "DELETE FROM topic WHERE kind = 'gap' AND lower(title) = lower(%s) AND NOT edited_by_owner",
            (title.strip(),)).rowcount
    for g in plan.get("gaps") or []:
        title = " ".join((g.get("title") or "").split())[:120]
        if not title or page(title):
            continue
        near = page(g.get("page") or "")
        ws = near["workspace_id"] if near else home
        tally["gaps"] = tally.get("gaps", 0) + conn.execute(
            """INSERT INTO topic (workspace_id, slug, title, summary, kind, gap_reason, parent_id)
               SELECT %s, %s, %s, '', 'gap', %s, %s WHERE NOT EXISTS (
                   SELECT 1 FROM topic WHERE kind = 'gap' AND lower(title) = lower(%s))
               ON CONFLICT (workspace_id, slug) WHERE type_key IS NULL DO NOTHING""",
            (ws, "gap-" + wiki_svc.slugify(title), title, (g.get("reason") or "")[:400],
             near["id"] if near else None, title)).rowcount
    enc.tidy(conn, scope)
    return {"tally": tally, "touched": touched}


# --------------------------------------------------------------------------- the incremental organiser

async def organise(ctx: JobContext, scope: str = "live") -> dict[str, Any]:
    """New claims: seed pages for research questions nothing covers, place the claims, shape what changed."""
    conn = ctx.conn
    todo = enc.unplaced(conn, scope)
    if not todo:
        return {"placed": 0, "reason": "every claim is on a page", "top": await top(ctx, scope)}
    seeded = []
    runs: dict[Any, dict[str, Any]] = {}
    for c in todo:
        if c.get("run_id") and c["run_id"] not in runs:
            runs[c["run_id"]] = c
    for run_id, c in runs.items():
        n = sum(1 for x in todo if x.get("run_id") == run_id)
        if n >= 3 and _uncovered(conn, c.get("run_prompt") or c.get("run_title") or "", scope):
            seeded.append(await seed(ctx, c.get("run_prompt") or c["run_title"], c["workspace_id"], scope))
    before = _claim_pages(conn, scope)
    placed = await place(ctx, todo, scope)
    after = _claim_pages(conn, scope)
    changed = [pid for pid, n in after.items() if before.get(pid) != n]
    shaped = await shape(ctx, changed, scope, rounds=1) if changed else {}
    return {"seeded": seeded, **placed, "changed_pages": len(changed), "shape": shaped, "top": await top(ctx, scope)}


def _claim_pages(conn: Any, scope: str) -> dict[str, int]:
    return {str(r["topic_id"]): r["n"] for r in conn.execute(
        """SELECT ct.topic_id, count(*) n FROM claim_topic ct JOIN topic t ON t.id = ct.topic_id
           WHERE t.type_key IS NOT NULL AND t.status = ANY(%s) GROUP BY 1""", (enc.statuses(scope),))}


SEED_SIMILARITY = 0.55


def _uncovered(conn: Any, question: str, scope: str) -> bool:
    """Whether no page is close to the question, so its subject needs seeding."""
    if not question.strip():
        return False
    ps = enc.pages(conn, scope)
    if not ps:
        return True
    from intelligence.services import search
    q = search.embedder().query(question)
    best = max(sum(a * b for a, b in zip(q, v)) for v in enc._vecs([enc.page_text(p) for p in ps]))
    return best < SEED_SIMILARITY
