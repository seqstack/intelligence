"""Lessons: cleaning model output, learning paths, progress and spaced recall."""

from fastapi.testclient import TestClient

from intelligence.services import lessons, wiki
from tests.conftest import TEST_DSN
from tests.test_services import _outcome, claims_from_job, ws  # noqa: F401  (fixture)
from tests.test_wiki import _ctx, _run

RAW = {
    "lede": "Pages get indexed.", "level": "core", "minutes": 9, "prerequisites": ["basics", "nope"],
    "goals": ["tell indexed pages apart", ""],
    "idea_md": "Noindex keeps pages out [1]. Bogus [9].",
    "body_md": "## How\nNoindex excludes [1]. Offers needed [2].",
    "example": {"title": "A shop", "intro_md": "One page [2].", "format": "code", "language": "JSON",
                "content": '{"a": 1} «1»\n{"b": 2} «2»\n{"c": 3} «7»', "notes": ["First [1].", "Second [5]."],
                "try_it_md": "What if [2]?"},
    "mistakes": [{"title": "Indexing everything", "why_md": "No [1].", "fix": "Don't."}, {"title": "", "why_md": "",
                                                                                         "fix": ""}],
    "questions": [{"q": "Does noindex keep a page out?", "answer": "Yes [1].", "claims": [1, 4]},
                  {"q": "Need offers?", "answer": "Yes.", "claims": [2]},
                  {"q": "", "answer": "x", "claims": []}],
    "cheatsheet": [{"label": "Remember", "items": ["noindex", ""]}, {"label": "Empty", "items": []}],
    "open_questions": ["Q?"],
}


def test_clean_lesson_keeps_only_valid_citations_markers_and_prereqs():
    out = lessons.clean_lesson(RAW, 2, {"basics": "t-basics"})
    assert out["level"] == "core" and out["minutes"] == 9
    assert out["prerequisites"] == ["t-basics"]
    assert out["goals"] == ["tell indexed pages apart"]
    assert "[9]" not in out["idea_md"] and "[1]" in out["idea_md"]
    ex = out["example"]
    assert ex["format"] == "code" and ex["language"] == "json"
    assert "«1»" in ex["content"] and "«2»" in ex["content"] and "«7»" not in ex["content"]
    assert ex["notes"] == ["First [1].", "Second ."]
    assert [m["title"] for m in out["mistakes"]] == ["Indexing everything"]
    assert out["questions"][0] == {"q": "Does noindex keep a page out?", "answer": "Yes .", "claims": [1]}
    assert len(out["questions"]) == 2
    assert out["cheatsheet"] == [{"label": "Remember", "items": ["noindex"]}]
    assert lessons.clean_lesson({"level": "expert", "example": {"content": ""}}, 1, {})["example"] is None


def _lesson_topic(conn, ws, monkeypatch, raw=RAW):
    from intelligence.jobs.context import JobContext
    from intelligence.jobs import wiki as wj

    claims_from_job(conn, ws)
    claims = wiki.current_claims(conn, ws)
    tid = wiki.create_topic(conn, ws, "Indexing", "How pages get indexed")
    for c in claims[:2]:
        wiki.assign_claim(conn, tid, c["claim_id"])

    async def fake(self, prompt, profile):
        if profile.name == "lesson_check":
            return _outcome(structured={"issues": []})
        assert profile.name == "topic_article" and "Teaching" in prompt
        return _outcome(structured=raw)

    monkeypatch.setattr(JobContext, "session", fake)
    assert _run(wj.topic_article, _ctx(conn, ws, "topic_article", {"topic_id": str(tid)}))[0] == "completed"
    return tid


def test_article_job_stores_lesson_and_page_shows_it(conn, ws, monkeypatch):
    tid = _lesson_topic(conn, ws, monkeypatch)
    page = wiki.get_topic(conn, tid)
    lesson = page["article"]["lesson"]
    assert lesson["level"] == "core" and len(lesson["questions"]) == 2
    assert page["learned_at"] is None and page["path"] is None and page["research"] == []
    assert "confidence" in page["article"]["citations"][0]


def test_learning_and_recall_schedule(conn, ws, monkeypatch):
    tid = _lesson_topic(conn, ws, monkeypatch)
    # Rating one question in the lesson creates an item and schedules it.
    r = lessons.rate_question(conn, tid, 1, "not")
    assert r["step"] == 0 and r["last_result"] == "not"
    assert wiki.get_topic(conn, tid)["article"]["lesson"]["questions"][1]["last_result"] == "not"
    assert lessons.rate_question(conn, tid, 9, "got") is None

    out = lessons.set_learned(conn, tid, True)
    assert out == {"learned": True, "added": 1, "retired": 0}
    assert lessons.due(conn, ws)["total"] == 2 and lessons.due(conn, ws)["learned_topics"] == 1

    conn.execute("UPDATE recall_item SET due_at = now() - interval '1 minute'")
    d = lessons.due(conn, ws)
    assert d["due"] == 2 and len(d["items"]) == 2 and d["items"][0]["topic_title"] == "Indexing"
    item = d["items"][0]["id"]
    steps = []
    for _ in range(3):
        steps.append(lessons.rate(conn, item, "got")["step"])
    assert steps == [1, 2, 3]
    gap = conn.execute("SELECT due_at - now() AS g FROM recall_item WHERE id = %s", (item,)).fetchone()["g"]
    assert 29 <= gap.days <= 30  # the third correct recall waits INTERVALS[2] days
    assert lessons.rate(conn, item, "not")["step"] == 0

    # A rewritten lesson retires questions it no longer asks and adds new ones.
    raw = {**RAW, "questions": [{"q": "Brand new?", "answer": "Yes.", "claims": [1]}]}
    _lesson_topic_rewrite(conn, ws, tid, monkeypatch, raw)
    live = {r["question"] for r in conn.execute("SELECT question FROM recall_item WHERE NOT retired")}
    assert live == {"Brand new?"}

    assert lessons.set_learned(conn, tid, False)["learned"] is False
    assert lessons.due(conn, ws)["total"] == 0


def _lesson_topic_rewrite(conn, ws, tid, monkeypatch, raw):
    from intelligence.jobs.context import JobContext
    from intelligence.jobs import wiki as wj

    async def fake(self, prompt, profile):
        return _outcome(structured=raw)

    monkeypatch.setattr(JobContext, "session", fake)
    assert _run(wj.topic_article, _ctx(conn, ws, "topic_article", {"topic_id": str(tid)}))[0] == "completed"


def test_learning_path_orders_by_level_and_prerequisites(conn, ws):
    root = wiki.create_topic(conn, ws, "Product data", "")
    a = wiki.create_topic(conn, ws, "Advanced bits", "", parent_id=root)
    b = wiki.create_topic(conn, ws, "Merchant listings", "", parent_id=root)
    c = wiki.create_topic(conn, ws, "Snippets", "", parent_id=root)

    def article(tid, level, prereqs=()):
        conn.execute("""INSERT INTO topic_article (topic_id, version, lede, body_md, claim_version_ids, lesson)
                        VALUES (%s, 1, '', 'x', '{}', %s)""",
                     (tid, __import__("psycopg").types.json.Jsonb({"level": level, "prerequisites": list(prereqs)})))

    article(root, "basics")
    article(a, "advanced")
    article(b, "core", [str(c)])  # merchant listings needs snippets first
    article(c, "core")
    lessons.set_learned(conn, root, True)
    t = conn.execute("SELECT * FROM topic WHERE id = %s", (b,)).fetchone()
    path = lessons.learning_path(conn, t)
    assert [s["title"] for s in path["steps"]] == ["Product data", "Snippets", "Merchant listings", "Advanced bits"]
    assert path["learned"] == 1 and [s["current"] for s in path["steps"]] == [False, False, True, False]
    alone = wiki.create_topic(conn, ws, "Alone", "")
    assert lessons.learning_path(conn, conn.execute("SELECT * FROM topic WHERE id = %s", (alone,)).fetchone()) is None


def test_learning_endpoints(conn, ws, monkeypatch):
    monkeypatch.setenv("INTELLIGENCE_DSN", TEST_DSN)
    from intelligence import api

    tid = _lesson_topic(conn, ws, monkeypatch)
    with TestClient(api.app) as client:
        assert client.post(f"/api/topics/{tid}/recall", json={"index": 0, "result": "maybe"}).status_code == 422
        assert client.post(f"/api/topics/{tid}/recall", json={"index": 0, "result": "got"}).json()["step"] == 1
        assert client.post(f"/api/topics/{tid}/learned", json={"learned": True}).json()["learned"] is True
        r = client.post(f"/api/topics/{tid}/research", json={"question": "Does X apply to Y?"}).json()
        page = client.get(f"/api/topics/{tid}").json()
        assert page["learned_at"] and page["research"][0]["id"] == r["id"]
        assert page["research"][0]["question"] == "Does X apply to Y?"
        assert client.get(f"/api/workspaces/{ws}/recall").json()["total"] == 2
        assert client.get(f"/api/workspaces/{ws}/wiki").json()["topics"][0]["learned"] is True
        assert client.get("/api/home").json()["recall"] == []  # nothing due until the first interval passes
        conn.execute("UPDATE recall_item SET due_at = now() - interval '1 minute'")
        assert client.get("/api/home").json()["recall"][0]["due"] == 2
