"""Stage lessons (plans/learning-plans.md).

Each stage of a learning plan is taught in a conversation of its own, shown on the project page. A lesson knows the
plan in brief, what earlier stages taught, the owner's notes, this stage's encyclopedia pages and its own turns: not
the planning conversation, which stays for changing the plan. So a lesson question costs what a lesson needs, however
long the planning conversation grew.

Answers may carry a figure when a picture explains better than words: a plot (the page draws it from the formula, so
it is exact), a diagram (Mermaid, laid out by the page) or a sketch (plain SVG, stripped to shapes and labels). They
are fenced blocks in the answer's markdown, so they stream, keep and copy like the text.

Quizzes are taken in the lesson (jobs/quiz.py); its answers see how the owner did.

Marking a stage done writes what its lesson and its quizzes taught into the stage (``learned``); the next lessons build
on it.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any

import psycopg

from intelligence.db import repo
from intelligence.jobs import ask_api, converse
from intelligence.jobs.context import S, obj
from intelligence.services import GateError

FIGURES = """Figures. Add one only when a picture explains it better than words: a graph, a shape, a process with
steps, how parts connect. Never for definitions, history or background, never for a point the text already makes
clearly, never as decoration, and at most one per part of the lesson. When the owner asks you to draw something, do.
A figure is a fenced block inside answer_md, followed by a line that starts "Figure:" and says in one sentence what to
see in it. Three kinds:

```plot
{"x": [0, 6.3], "xticks": "pi", "curves": [{"f": "sin(x)", "label": "sin x"}, {"f": "cos(x)", "label": "cos x", "dashed": true}], "points": [{"x": 1.5708, "y": 1, "label": "peak"}], "segments": [{"from": [0.8, 1], "to": [2.3, 1], "label": "slope 0"}]}
```
A plot draws functions of x, exactly: the page computes the curves. JSON only. "x" is the range; "y" (a range) is
optional; "xticks": "pi" labels the x axis in multiples of π/2. Each part is optional: "curves" (f in x, using + - * /
^, parentheses, sin cos tan asin acos atan sinh cosh tanh exp ln log10 sqrt abs, pi and e; "dashed": true for a second
curve to compare), "points" (x, y, label), "segments" (straight lines such as a tangent or a secant: from [x, y], to
[x, y], label) and "areas" (shade under f between "from" and "to", for integrals). Graphs of functions are always
plots, never sketches.

```diagram
flowchart LR
  A[DNA] -->|transcription| B[mRNA] -->|translation| C[Protein]
```
A diagram shows steps, cycles, hierarchies and how parts connect, in Mermaid syntax (flowchart, sequenceDiagram,
stateDiagram-v2 or timeline), up to about 12 nodes. With more than four steps, go top-down (flowchart TD) so the
labels stay readable. Put labels with brackets, parentheses or quotes in double quotes:
A["f(x) = x²"].

```svg
<svg viewBox='0 0 420 200'><rect x='40' y='50' width='220' height='120'/><rect class='soft accent' x='40' y='20' width='220' height='30'/><text x='150' y='115' text-anchor='middle'>f · g</text></svg>
```
A sketch is a shape or a picture of an idea that neither a plot nor a diagram fits, in plain SVG: rect, circle,
ellipse, line, polyline, polygon, path, text and g. No colours and no style attributes: lines and text take the
page's colour; class="accent" marks what the eye should go to, class="soft" gives a shaded fill, class="muted" is for
secondary lines and labels. A viewBox up to 640 wide and 360 high, text 12–16 units tall. It is shown as an
illustration, not to scale. Quote its attributes with single quotes, as above: a double quote inside answer_md
must be escaped, and one missed ends the answer there."""

LESSON_INSTRUCTIONS = """You are the owner's tutor for one stage of a learning plan they are working through in
Intelligence, their personal knowledge base. <lesson> says what the plan is, where the owner stands and what this
stage covers. Each question's message adds <context>: this stage's encyclopedia pages and other claims that match.
If you need more, use search_knowledge, or read_page for a page ref in <context>.

How to teach:
- Teach this stage. Earlier stages are known: build on them, and refer back where it helps. Later stages come later:
  when something belongs there, say so in a line and move on.
- Teach in parts small enough to take in at once: the idea, the intuition behind it, a worked example, and where it
  helps one short exercise for the owner to try, its answer held back. End a part by saying what comes next.
- Asked to start the lesson, say in a line or two which parts this stage has, then teach the first.
- "Next part" means the next part this lesson hasn't taught yet. Quizzes are taken in the lesson's quiz cards, which
  the app marks; <quizzes>, when given, says how the owner did. Build on it: when they missed something and no later
  quiz got it right, come back to it where it fits, briefly, without making a show of it. If the owner asks you
  directly to test them, set two or three short exercises, answers held back. When the owner answers an exercise,
  check it: say what is right, correct what isn't, and show the step that went wrong.
- Fit the owner's notes and the plan's method: the book they use, how they like to study.
- Write every formula and expression in LaTeX, even short ones: inline between \\( and \\), e.g. \\(x^{1/2}\\) or
  \\(\\frac{1}{2\\sqrt{x}}\\); an equation worth its own line between \\[ and \\], on lines of its own. Never use $
  for maths. A plain letter for a variable in a sentence ("where x is the time") needs none. Inside a table, write
  absolute values as \\lvert x \\rvert, not with |.

""" + FIGURES + "\n\n" + ask_api.OPEN_RULES

LEARNED_INSTRUCTIONS = """The owner has finished one stage of a learning plan. From the lesson below, write what it
taught, for the lessons of later stages to build on: the ideas, results and methods it covered, what the owner
practised and how that went, and anything they found hard or left open. <quizzes>, when given, holds their quiz
results: say what they got right, and name what they still found hard ("still unsure about…"), unless a later retry
got it right. Three to six short lines, written to the owner as "you", maths in Unicode. Only what the lesson actually
did."""

LEARNED_SCHEMA = obj({"learned": S})

START = "Start the lesson."


# --------------------------------------------------------------------------- a stage and its lesson

def _stage(conn: psycopg.Connection, stage_id: Any) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    """(stage, project, all the project's stages)."""
    st = conn.execute("SELECT * FROM project_stage WHERE id = %s", (stage_id,)).fetchone()
    project = st and conn.execute("SELECT * FROM project WHERE id = %s AND deleted_at IS NULL",
                                  (st["project_id"],)).fetchone()
    if not st or not project:
        raise GateError("that stage no longer exists")
    return st, project, converse._stages(conn, project["id"])


def name(st: dict[str, Any], stages: list[dict[str, Any]]) -> str:
    return f"Stage {st['label'] or next(i for i, s in enumerate(stages) if s['id'] == st['id']) + 1}"


def lesson_of(conn: psycopg.Connection, stage_id: Any) -> dict[str, Any] | None:
    return conn.execute("SELECT * FROM ask_thread WHERE stage_id = %s AND deleted_at IS NULL", (stage_id,)).fetchone()


def open_lesson(conn: psycopg.Connection, project_id: Any, stage_id: Any) -> dict[str, Any]:
    """The stage's lesson, a conversation of its own: made the first time it is opened."""
    st, project, stages = _stage(conn, stage_id)
    if str(project["id"]) != str(project_id):
        raise GateError("that stage belongs to another project")
    if (t := lesson_of(conn, stage_id)) is not None:
        return t
    t = conn.execute(
        """INSERT INTO ask_thread (workspace_id, title, mode, web, stage_id) VALUES (%s, %s, 'open', false, %s)
           ON CONFLICT (stage_id) WHERE stage_id IS NOT NULL AND deleted_at IS NULL DO NOTHING RETURNING *""",
        (project["workspace_id"], f"Lesson: {name(st, stages)} · {st['title']}"[:160], stage_id)).fetchone()
    t = t or lesson_of(conn, stage_id)  # opened twice at once: the other one made it
    repo.audit(conn, "owner", "lesson.opened", "ask_thread", t["id"], stage_id=str(stage_id))
    return t


def brief(project: dict[str, Any], stages: list[dict[str, Any]], st: dict[str, Any]) -> str:
    """The plan in brief, where the owner stands and this stage: the lesson's standing context (cached)."""
    parts = project["parts"] or {}
    out = ["<lesson>", f"The plan: \"{project['title']}\". {converse._clean(parts.get('status'), 300)}".strip()]
    if parts.get("method"):
        out.append("How the owner studies: " + "; ".join(parts["method"][:6]))
    if parts.get("resources"):
        out.append("Resources: " + "; ".join(r["title"] + (f" ({r['by']})" if r.get("by") else "")
                                             + (" — start here" if r.get("start_here") else "")
                                             for r in parts["resources"][:8]))
    out.append("\nStages:")
    for s in stages:
        state = "this lesson" if s["id"] == st["id"] else {"done": "done", "now": "current"}.get(s["state"], "later")
        out.append(f"- {name(s, stages)}: {s['title']}" + (" (optional)" if s["optional"] else "") + f" — {state}")
        if s["position"] < st["position"] or s["state"] == "done":
            taught = converse._clean(s["learned"] or s["covered"], 700)
            if taught:
                out.append(f"  What it taught: {taught}")
    out += ["", f"This stage: {name(st, stages)} · {st['title']}", f"What it covers: {st['content'] or st['title']}"]
    if st["why"]:
        out.append(f"Why it matters: {st['why']}")
    if st["covered"]:
        out.append(f"Already touched on while planning: {converse._clean(st['covered'], 1200)}")
    out.append("</lesson>")
    return "\n".join(out)


def stage_pages(conn: psycopg.Connection, st: dict[str, Any]) -> list[str]:
    """Ids of the stage's encyclopedia pages: those its research filled, then those picked when the plan was saved."""
    return [str(p["id"]) for p in converse._stage_view(conn, [st])[0]["pages"]]


def context(conn: psycopg.Connection, k: ask_api.Knowledge, pages: list[str], query: str, carried: list[str],
            emb: Any = None) -> tuple[str, set[str], dict[str, Any]]:
    """The question's context in a lesson: claims cited earlier in the lesson, the stage's pages in full, then the
    pages and claims that best match the question, within the same budget as a focused answer."""
    from intelligence.services import search
    budget = int(ask_api.FOCUS_TOKENS * ask_api.CHARS_PER_TOKEN)
    shown: set[str] = set()
    out = ["<context>"]
    size = lambda: sum(len(x) + 1 for x in out)  # noqa: E731
    earlier = [cid for cid in carried if cid in k.claims]
    if earlier:
        out.append("\n## Claims cited earlier in this lesson")
        for cid in earlier:
            shown.add(cid)
            out.append(k.claim_line(cid, where=True))
    r = search.rank(conn, query, emb)
    mine = [p for p in pages if p in k.by_id]
    out.append("\n# This stage's pages" if mine else
               "\nThis stage's pages are still being researched. Teach from what matches below and from what you know.")
    picked: list[str] = []
    prefer = {cid for cid, _ in r["claims"][:ask_api.LIMIT_PREFER]}
    matched = [p for p in ask_api.page_order(k, r["pages"]) if p not in mine]
    for i, pid in enumerate(mine + matched):
        left = budget - size()
        if len(picked) >= ask_api.MAX_PAGES or left < budget * 0.15:
            break
        if i == len(mine) and mine:
            out.append("\n# Other pages that match")
        out += k.page_lines(k.by_id[pid], shown, limit=int(left * 0.6), prefer=prefer)
        picked.append(pid)
    others = [cid for cid, _ in r["claims"] if cid in k.claims and cid not in shown][:ask_api.MAX_OTHER_CLAIMS]
    if others:
        out.append("\n## Other claims that match")
        for cid in others:
            line = k.claim_line(cid, where=True)
            if size() + len(line) > budget:
                break
            shown.add(cid)
            out.append(line)
    related = [p for p in mine + matched if p not in picked]
    if related:
        out.append("\n## Related pages not shown (read_page shows them)")
        out += [f"- [{ask_api.page_ref(p)}] {k.by_id[p]['title']}" for p in related[:8]]
    out.append("</context>")
    return "\n".join(out), shown, {"pages": [ask_api.page_ref(p) for p in picked], "lists": r.get("lists")}


async def answer(conn: psycopg.Connection, k: ask_api.Knowledge, thread: dict[str, Any], question: str,
                 history: list[dict[str, Any]], carried: list[str], effort: str, *, usage: Any = None,
                 notes: str = "", web: str = "") -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], int,
                                                          dict[str, Any]]:
    """One answer in a stage's lesson, as ask_api's focused answer returns it."""
    from intelligence.services import search
    st, project, stages = _stage(conn, thread["stage_id"])
    query = f"{st['title']}. {st['content']} {question if question != START else ''}".strip()

    def prepare() -> tuple[str, set[str], dict[str, Any]]:
        search.refresh(conn)
        return context(conn, k, stage_pages(conn, st), query, carried)

    ask_api.say("Opening this stage's pages")
    ctx, shown, picked = await asyncio.to_thread(prepare)
    first = set(shown)
    ask_api.say(f"Reading {len(shown)} checked {'claim' if len(shown) == 1 else 'claims'}" if shown
                else "Nothing in your encyclopedia covers this stage yet")
    # The history the answer sees is the last few turns; earlier questions are listed so "next part" knows what was
    # taught already.
    older = history[:-ask_api.MAX_HISTORY]
    if older:
        ctx += ("\n\n<lesson_so_far>\nEarlier in this lesson the owner asked:\n"
                + "\n".join(f"- {h['question'][:200]}" for h in older) + "\n</lesson_so_far>")
    from intelligence.jobs import quiz
    results = quiz.results_text(conn, thread["id"])
    if results:
        ctx += f"\n\n<quizzes>\n{results}\n</quizzes>"
    if web:
        ctx += f"\n\n{web}"

    async def tool(tname: str, args: dict[str, Any]) -> tuple[str, bool]:
        label = ask_api._tool_label(k, {"tool": tname, "input": args})
        ask_api.say(label[:1].upper() + label[1:])
        return await asyncio.to_thread(ask_api.run_tool, conn, k, tname, args, shown)

    u = usage or ask_api._Usage()
    before = u.calls
    raw, record, calls = await ask_api.call_focused(brief(project, stages, st), ctx, history, question, tool, effort,
                                                    instructions=LESSON_INSTRUCTIONS, notes=notes, usage=u)
    visible = {ask_api.claim_ref(cid): k.claims[cid] for cid in shown}
    trace = {"first_shown": first, "pages_shown": picked["pages"], "shown": len(shown),
             "tools": [{"tool": c["tool"], "input": c["input"], "label": ask_api._tool_label(k, c)} for c in calls],
             "rounds": record["calls"] - before - 1}
    return raw, record, visible, len(shown), trace


OPEN_FIGURE = re.compile(r"```(plot|diagram|mermaid|svg)[^\n]*(?:\n(?:(?!```)[\s\S])*)?$")
FIGURE_NAME = {"plot": "plot", "diagram": "diagram", "mermaid": "diagram", "svg": "sketch"}


def cut_figure(answer_md: str) -> tuple[str, bool]:
    """An answer that ends inside a figure lost the rest of its text (a quote Claude didn't escape ends the JSON
    string there): the unfinished figure is replaced by a note, so the page doesn't show half a figure as code."""
    m = OPEN_FIGURE.search(answer_md)
    if not m:
        return answer_md, False
    note = (f"*The {FIGURE_NAME[m.group(1)]} was cut off before it was finished, and the answer with it. "
            "Press “Draw it” to try again.*")
    return (answer_md[:m.start()].rstrip() + "\n\n" + note).strip(), True


# --------------------------------------------------------------------------- finishing a stage

async def finish(conn: psycopg.Connection, project_id: Any, stage_id: Any, effort: str = "low") -> dict[str, Any]:
    """Mark a stage done. When it has a lesson, what the lesson taught is written into the stage first, for the next
    lessons. If that can't be written, the stage is still done and the reason comes back."""
    st, project, _ = _stage(conn, stage_id)
    if str(project["id"]) != str(project_id):
        raise GateError("that stage belongs to another project")
    learned, problem = None, None
    t = lesson_of(conn, stage_id)
    if t is not None and conn.execute("SELECT 1 FROM research_job WHERE thread_id = %s AND kind = 'ask' "
                                      "AND status = 'completed' LIMIT 1", (t["id"],)).fetchone():
        try:
            from intelligence.jobs import quiz
            results = quiz.results_text(conn, t["id"], limit=8000)
            out = await converse._structured(conn, t, "lesson", LEARNED_INSTRUCTIONS,
                                             f"<lesson>\n{converse.transcript(conn, t['id'])}\n</lesson>"
                                             + (f"\n\n<quizzes>\n{results}\n</quizzes>" if results else ""),
                                             LEARNED_SCHEMA, effort)
            learned = (out.get("learned") or "").strip()[:3000]
            conn.execute("UPDATE project_stage SET learned = %s WHERE id = %s", (learned, stage_id))
        except GateError as e:
            problem = f"The stage is done, but what the lesson taught couldn't be written: {e}"
    now = converse.set_stage(conn, project_id, stage_id, "done")
    return {"current": now, "learned": learned, "problem": problem}
