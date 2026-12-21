"""The Today page: the fact of the day (picked by Claude, with a rule as fallback), saving a fact for review, the
learning plan in hand and the week's growth. Sessions are stubbed."""

from datetime import UTC, date, datetime

import anyio
import pytest

from intelligence.db import repo
from intelligence.jobs import today as today_job
from intelligence.jobs.context import JobContext
from intelligence.services import encyclopedia as enc
from intelligence.services import today
from tests.test_encyclopedia import make_claims, subject
from tests.test_services import _outcome, ws  # noqa: F401  (fixture)
from tests.test_wiki import _ctx

FACTS = [
    "Appel and Haken proved the Four Colour Theorem in 1976, the first major theorem proved with a computer.",
    "Pinot Noir is the most planted grape in Champagne, covering about 38% of the vineyard area.",
    "PacBio's Q3 revenue was $40.6M against $38.4M a year earlier, on instruments and consumables.",
]


@pytest.mark.parametrize("text,fig", [
    ("Herod's sons were strangled at Sebaste in 7 BCE on their father's order.", "7 BCE"),
    ("Pinot Noir covers about 38% of Champagne's vineyard area.", "38%"),
    ("Gödel published his incompleteness theorems in 1931 in a German journal.", "1931"),
    ("Clusters of more than 7,000 atoms have been made to interfere like waves.", "7,000 atoms"),
    ("A wavefunction describes the state of a quantum system.", None),
])
def test_the_figure_a_fact_turns_on(text, fig):
    assert today.figure(text) == fig


def _facts_on_a_page(conn, ws_id):
    s = subject(conn, "Mixed")
    page = enc.create_page(conn, s, "Curiosities", "overview")
    _, ids = make_claims(conn, ws_id, FACTS)
    conn.execute("UPDATE claim_version SET confidence = 'high', status = 'reviewed' WHERE claim_id = ANY(%s)", (ids,))
    for cid in ids:
        conn.execute("INSERT INTO claim_topic (claim_id, topic_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                     (cid, page))
    conn.execute("UPDATE topic SET status = 'live' WHERE id = %s", (page,))
    return page, ids


def test_until_claude_picks_a_rule_does_and_a_day_keeps_its_fact(conn, ws):
    page, ids = _facts_on_a_page(conn, ws)
    day = date(2026, 12, 13)
    first = today.fact(conn, day=day)
    assert first["picked"] is False and first["figure"] in first["text"] and first["topic_id"] == page
    assert today.fact(conn, day=day)["claim_id"] == first["claim_id"]  # the same day, the same fact
    assert today.fact(conn, offset=1, day=day)["claim_id"] != first["claim_id"]  # "another fact"


def test_claude_picks_the_days_facts_word_for_word(conn, ws, monkeypatch):
    """Claude only chooses: a figure not in the claim's text falls back to the one a rule finds, an unknown ref is
    dropped, and the facts shown are the claims as written."""
    page, ids = _facts_on_a_page(conn, ws)
    day = date(2026, 12, 13)
    today.ensure_picks(conn, day)
    today.ensure_picks(conn, day)  # once a day
    jobs = conn.execute("SELECT * FROM research_job WHERE kind = 'today_facts'").fetchall()
    assert len(jobs) == 1 and jobs[0]["input"] == {"day": "2026-12-13"}
    short = today.shortlist(conn)
    ref = {c["statement"]: f"c{i}" for i, c in enumerate(short)}
    prompts = []

    async def fake(self, prompt, profile):
        prompts.append(prompt)
        return _outcome(structured={"picks": [
            {"ref": ref[FACTS[0]], "figure": "1976", "why": "a first"},
            {"ref": ref[FACTS[1]], "figure": "nearly two fifths", "why": "made up figure"},
            {"ref": "c99", "figure": "1", "why": "no such claim"}]})
    monkeypatch.setattr(JobContext, "session", fake)
    ctx = _ctx(conn, ws, "today_facts", {"day": "2026-12-13"})
    assert anyio.run(today_job.today_facts, ctx) == ("completed", None)
    assert "Skip prices" in prompts[0] and FACTS[1] in prompts[0] and FACTS[2] not in prompts[0]
    repo.update_job(conn, ctx.id, status="completed", finished_at=datetime.now(UTC))
    f = today.fact(conn, day=day)
    assert f["picked"] and f["text"] == FACTS[0] and f["figure"] == "1976" and f["of"] == 2
    assert today.fact(conn, offset=1, day=day)["figure"] == "38%"


def _picked_on(conn, ws_id, page, day, claim_id, fig):
    jid = repo.enqueue_job(conn, ws_id, "Pick", kind="today_facts", actor="system", title="Facts of the day",
                           input={"day": day})
    repo.update_job(conn, jid, status="completed", finished_at=datetime.now(UTC), output={"day": day,
                    "picks": [{"claim_id": str(claim_id), "topic_id": str(page), "figure": fig, "why": ""}]})


def test_a_picked_fact_comes_back_only_when_the_others_have_had_their_turn(conn, ws):
    page, ids = _facts_on_a_page(conn, ws)
    _picked_on(conn, ws, page, "2026-12-13", ids[0], "1976")
    offered = lambda d, keep=1: [r["statement"] for r in today.shortlist(conn, day=d, keep=keep)]  # noqa: E731
    assert offered(date(2026, 12, 14)) == [FACTS[1]]
    assert offered(date(2027, 6, 1)) == [FACTS[1]]  # months on, still not until the others have been picked
    assert FACTS[0] in offered(date(2026, 12, 13))  # only earlier days count
    _picked_on(conn, ws, page, "2026-12-14", ids[1], "38%")
    assert offered(date(2026, 12, 15)) == [FACTS[0]]  # all used: the one picked longest ago comes back first
    assert offered(date(2026, 12, 15), keep=2) == [FACTS[0], FACTS[1]]


def test_a_saved_fact_asks_for_its_figure(conn, ws):
    page, ids = _facts_on_a_page(conn, ws)
    out = today.save_fact(conn, ids[0], page)
    item = conn.execute("SELECT * FROM recall_item WHERE topic_id = %s", (page,)).fetchone()
    assert out["saved"] and item["answer"] == "1976" and "in ____," in item["question"]
    assert item["due_at"] > conn.execute("SELECT now() AS n").fetchone()["n"]
    today.save_fact(conn, ids[0], page)  # saving again keeps one question
    assert conn.execute("SELECT count(*) AS n FROM recall_item WHERE topic_id = %s", (page,)).fetchone()["n"] == 1


def test_the_plan_in_hand_and_the_weeks_growth(conn, ws):
    p = conn.execute("""INSERT INTO project (workspace_id, title, kind) VALUES (%s, 'Relearning calculus', 'learning')
                        RETURNING id""", (ws,)).fetchone()["id"]
    for pos, (title, state) in enumerate([("Warm-up", "done"), ("Limits", "now"), ("Integrals", "later")]):
        conn.execute("INSERT INTO project_stage (project_id, position, title, state) VALUES (%s, %s, %s, %s)",
                     (p, pos, title, state))
    plan = today.plan(conn)
    assert plan["title"] == "Relearning calculus" and plan["current"]["title"] == "Limits" and plan["done"] == 1
    # The week's facts count by the area of the encyclopedia they are in, not by subject.
    area = enc.create_page(conn, ws, "Mathematics", "overview")
    page = enc.create_page(conn, ws, "Graph theory", "overview", parent_id=area)
    _, ids = make_claims(conn, ws, FACTS[:2])
    for c in ids:
        enc.place(conn, c, page)
    g = today.growth(conn)
    assert len(g["days"]) == 7 and g["days"][-1]["n"] >= 2
    assert [(s["id"], s["name"], s["n"]) for s in g["subjects"]] == [(area, "Mathematics", 2)]


def test_each_picked_fact_gets_its_own_picture_for_the_card(conn, ws, monkeypatch):
    """After the pick, a picture is queued for each fact, first fact first; the card shows it instead of the
    page's banner, and a fact that has one is not drawn again."""
    from intelligence.jobs import wiki as wiki_job

    page, ids = _facts_on_a_page(conn, ws)
    picks = [{"claim_id": str(ids[0]), "topic_id": str(page)}, {"claim_id": str(ids[1]), "topic_id": str(page)}]
    assert today.enqueue_art(conn, ws, picks) == 2
    assert today.enqueue_art(conn, ws, picks) == 0  # already on the way
    queued = conn.execute("SELECT input->>'claim_id' AS c FROM research_job WHERE kind = 'fact_art' "
                          "ORDER BY run_after, created_at").fetchall()
    assert [q["c"] for q in queued] == [str(ids[0]), str(ids[1])]
    conn.execute("UPDATE research_job SET status = 'cancelled' WHERE kind = 'fact_art'")

    seen = {}

    async def fake_draw(session, ensure, style, subject, canvas):
        seen.update(subject=subject, canvas=canvas)
        return wiki_job.Drawn("<svg/>", None, "The picture shows a map.", "A coloured map", "test-model")
    monkeypatch.setattr(wiki_job, "draw_banner", fake_draw)
    ctx = _ctx(conn, ws, "fact_art", picks[0])
    assert anyio.run(today_job.fact_art, ctx) == ("completed", None)
    assert seen["canvas"] is wiki_job.FACT and (seen["canvas"].width, seen["canvas"].height) == (1440, 480)
    assert FACTS[0] in seen["subject"]["lede"]
    repo.update_job(conn, ctx.id, status="completed", finished_at=datetime.now(UTC))
    _picked_on(conn, ws, page, "2026-12-13", ids[0], "1976")
    f = today.fact(conn, day=date(2026, 12, 13))
    assert f["art_id"] and f["art_alt"] == "A coloured map" and f["banner_id"] is None
    ctx2 = _ctx(conn, ws, "fact_art", picks[0])
    assert anyio.run(today_job.fact_art, ctx2) == ("completed", "this fact already has a picture")
    assert today.enqueue_art(conn, ws, picks[:1]) == 0
