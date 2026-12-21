"""Wiki: sanitizer, style picking, organise/article/banner handlers with stubbed sessions, staleness."""

import random

import anyio
import pytest

from intelligence.db import repo
from intelligence.jobs.context import JobContext
from intelligence.runtime import RateLimitMonitor
from intelligence.services import GateError, banner_styles, banners, knowledge, outline, wiki
from intelligence.services.banners import SvgRejected, sanitize_svg
from tests.test_services import _outcome, claims_from_job, ws  # noqa: F401  (fixture)

GOOD = """<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="800"
  viewBox="0 0 10 10" onload="alert(1)">
  <defs><linearGradient id="g"><stop offset="0" stop-color="#123"/></linearGradient>
    <pattern id="p" width="10" height="10"><circle r="2"/></pattern></defs>
  <rect width="1600" height="400" fill="url(#g)" style="fill:url(#g);behavior:url(x.htc)"/>
  <circle cx="5" cy="5" r="3" fill="url(https://evil.example/x)" onclick="x()"/>
  <path d="M0 0L10 10" stroke="red"/>
  <use xlink:href="#p"/><use href="https://evil.example/a.svg#x"/>
  <script>alert(1)</script><text>Hello</text>
  <foreignObject><div>x</div></foreignObject><image href="data:image/png;base64,AAAA"/>
</svg>"""


def test_sanitizer_keeps_drawing_and_strips_everything_active():
    out = sanitize_svg(GOOD)
    assert out.startswith('<svg xmlns="http://www.w3.org/2000/svg"')
    assert 'viewBox="0 0 1600 400"' in out and 'preserveAspectRatio="xMidYMid slice"' in out
    for bad in ("script", "onload", "onclick", "alert", "<text", "foreignObject", "<image", "evil.example",
                "behavior", 'width="800"', "data:"):
        assert bad not in out, bad
    assert 'fill="url(#g)"' in out and 'style="fill:url(#g)"' in out
    assert 'href="#p"' in out and "<path" in out


@pytest.mark.parametrize("raw,why", [
    ('<!DOCTYPE svg [<!ENTITY x "y">]><svg/>', "DOCTYPE"),
    ("<svg><rect/>", "well-formed"),
    ("<html><svg/></html>", "root"),
    ('<svg xmlns="http://www.w3.org/2000/svg"><rect/></svg>', "almost nothing"),
    ("<svg>" + "<g>" * 30 + "<rect/><rect/><rect/>" + "</g>" * 30 + "</svg>", "complex"),
])
def test_sanitizer_rejects(raw, why):
    with pytest.raises(SvgRejected, match=why):
        sanitize_svg(raw)


def test_sanitizer_accepts_fenced_output():
    body = '<svg xmlns="http://www.w3.org/2000/svg"><rect/><circle r="1"/><path d="M0 0"/></svg>'
    assert sanitize_svg(f"```svg\n{body}\n```").startswith("<svg")


def test_style_catalogue_and_pick():
    svg = [s for s in banner_styles.STYLES if s.renderer == "svg"]
    assert len(svg) == 45 and len(banner_styles.STYLES) == 60
    assert len({s.key for s in banner_styles.STYLES}) == 60
    rng = random.Random(1)
    recent = [s.key for s in svg[:5]]
    for _ in range(50):
        assert banner_styles.pick(recent, ["bauhaus"], rng).key not in {*recent, "bauhaus"}
    assert all(not s.public()["available"] for s in banner_styles.STYLES if s.renderer == "image")
    assert all(s.public()["about"] for s in banner_styles.STYLES)
    used = [s.key for s in svg[5:20]]
    for _ in range(30):
        assert banner_styles.pick(recent, None, rng, in_use=used).key in {s.key for s in svg[20:]}
    assert banner_styles.pick([], None, rng, in_use=[s.key for s in svg]).renderer == "svg"  # no image model
    every = [s.key for s in svg]
    assert banner_styles.pick(recent, None, rng, in_use=every).key not in recent  # falls back to topic-only


def _ctx(conn, ws, kind, input=None):
    jid = repo.enqueue_job(conn, ws, kind, kind=kind, input=input or {})
    conn.execute("UPDATE research_job SET run_after = now() - interval '1 hour' WHERE id = %s", (jid,))
    job = repo.claim_next_job(conn, "w")
    while job["id"] != jid:  # skip debounced/other jobs queued earlier
        repo.update_job(conn, job["id"], status="cancelled")
        job = repo.claim_next_job(conn, "w")
    return JobContext(conn, job, repo.get_workspace(conn, ws), RateLimitMonitor(repo.PgRateLimitStore(conn)))


def _run(fn, ctx):
    return anyio.run(fn, ctx)


def test_accepting_claims_schedules_one_debounced_organize(conn, ws):
    claims_from_job(conn, ws)
    jobs = conn.execute("SELECT * FROM research_job WHERE kind = 'wiki_organize'").fetchall()
    assert len(jobs) == 1 and jobs[0]["run_after"] > jobs[0]["created_at"]
    conn.execute("UPDATE workspace SET config = config || '{\"auto_wiki\": false}' WHERE id = %s", (ws,))
    conn.execute("DELETE FROM research_job WHERE kind = 'wiki_organize'")
    claims_from_job(conn, ws)
    assert conn.execute("SELECT count(*) n FROM research_job WHERE kind = 'wiki_organize'").fetchone()["n"] == 0


def test_organize_article_banner_flow(conn, ws, monkeypatch):
    from intelligence.jobs import wiki as wj

    _, cl = claims_from_job(conn, ws)
    owner_topic = wiki.create_topic(conn, ws, "My Indexing Notes", "owner words")
    plan = {"topics": [
        {"slug": "indexing", "title": "Indexing", "summary": "How pages get indexed", "parent_slug": "",
         "claims": ["c1", "c2"]},
        {"slug": "my-indexing-notes", "title": "Renamed by agent", "summary": "agent words", "parent_slug": "indexing",
         "claims": ["c1"]},
        {"slug": "noindex", "title": "Noindex", "summary": "", "parent_slug": "indexing", "claims": ["c1"]}],
        "gaps": [{"title": "Hreflang", "reason": "no claims on international sites", "parent_slug": "indexing"}]}
    sessions = []

    async def fake_session(self, prompt, profile):
        sessions.append(profile.name)
        if profile.name == "wiki_organize":
            assert "my-indexing-notes (OWNER): My Indexing Notes" in prompt
            return _outcome(structured=plan)
        if profile.name == "topic_article":
            assert "[1]" in prompt and "[2]" in prompt
            return _outcome(structured={"lede": "Pages get indexed.", "body_md": "## How\nNoindex excludes [1]. "
                                        "Offers needed [2]. Bogus [7].", "open_questions": ["Q?"]})
        return _outcome(structured={"motif_brief": "b", "alt": "a", "svg": GOOD})

    monkeypatch.setattr(JobContext, "session", fake_session)
    status, _ = _run(wj.wiki_organize, _ctx(conn, ws, "wiki_organize"))
    assert status == "completed"
    topics = {t["slug"]: t for t in conn.execute("SELECT * FROM topic WHERE workspace_id = %s", (ws,))}
    assert topics["my-indexing-notes"]["title"] == "My Indexing Notes"  # owner edits win
    assert topics["my-indexing-notes"]["parent_id"] is None
    idx = topics["indexing"]["id"]
    assert topics["gap-hreflang"]["kind"] == "gap" and topics["gap-hreflang"]["parent_id"] == idx
    assert len(wiki.topic_claims(conn, idx)) == 2

    art_job = conn.execute("SELECT * FROM research_job WHERE kind = 'topic_article' AND input->>'topic_id' = %s",
                           (str(idx),)).fetchone()
    assert art_job is not None
    ctx = _ctx(conn, ws, "topic_article", {"topic_id": str(idx)})
    assert _run(wj.topic_article, ctx)[0] == "completed"
    page = wiki.get_topic(conn, idx)
    assert "[7]" not in page["article"]["body_md"] and "[2]" in page["article"]["body_md"]
    assert [c["n"] for c in page["article"]["citations"]] == [1, 2]
    banner_job = conn.execute("SELECT * FROM research_job WHERE kind = 'topic_banner' AND input->>'topic_id' = %s",
                              (str(idx),)).fetchone()
    assert banner_job is not None

    ctx = _ctx(conn, ws, "topic_banner", {"topic_id": str(idx), "style_key": "bauhaus"})
    assert _run(wj.topic_banner, ctx)[0] == "completed"
    page = wiki.get_topic(conn, idx)
    assert page["banner"]["style_key"] == "bauhaus"
    first = page["banner"]["id"]

    # Locked banners are not replaced and cannot be regenerated without unlocking.
    banners.set_lock(conn, idx, True)
    with pytest.raises(GateError):
        wiki.enqueue_banner(conn, ws, idx)
    banners.store(conn, idx, style_key="memphis", svg="<svg/>", brief="", alt="", model=None, job_id=None)
    assert wiki.get_topic(conn, idx)["banner"]["id"] == first
    banners.set_lock(conn, idx, False)
    newest = wiki.get_topic(conn, idx)["banners"][0]["id"]
    banners.select(conn, idx, newest)
    assert wiki.get_topic(conn, idx)["banner"]["style_key"] == "memphis"
    assert banners.recent_styles(conn, idx) == ["memphis", "bauhaus"]

    # Revising a cited claim makes the article stale and flags the citation as changed.
    knowledge.revise_claim(conn, cl[0]["claim_id"], statement="Revised", rationale="newer docs")
    page = wiki.get_topic(conn, idx)
    assert page["article"]["status"] == "stale" and page["article"]["citations"][0]["changed"]
    assert wiki.article_needs_update(conn, idx)


def test_organize_puts_new_claims_on_existing_pages(conn, ws, monkeypatch):
    from intelligence.jobs import wiki as wj

    _, cl = claims_from_job(conn, ws)
    prompts = []

    async def fake(self, prompt, profile):
        prompts.append(prompt)
        return _outcome(structured={"topics": [], "gaps": []})

    monkeypatch.setattr(JobContext, "session", fake)
    _run(wj.wiki_organize, _ctx(conn, ws, "wiki_organize"))
    assert "Aim for about 1–3 topics for 2 claims" in prompts[0] and "(NEW)" not in prompts[0]  # empty wiki

    tid = wiki.create_topic(conn, ws, "Indexing")
    wiki.assign_claim(conn, tid, cl[0]["claim_id"])
    _run(wj.wiki_organize, _ctx(conn, ws, "wiki_organize"))
    lines = prompts[1].splitlines()
    placed = knowledge.current_version(conn, cl[0]["claim_id"])["statement"]
    fresh = knowledge.current_version(conn, cl[1]["claim_id"])["statement"]
    assert any(placed in x and "(NEW)" not in x for x in lines)
    assert any(fresh in x and x.endswith(f"(NEW): {fresh}") for x in lines)
    assert "Aim for about" not in prompts[1] and "Grow the wiki by adding to the pages it has" in prompts[1]


def test_owner_removal_is_respected_by_organize(conn, ws, monkeypatch):
    from intelligence.jobs import wiki as wj

    _, cl = claims_from_job(conn, ws)
    tid = wiki.create_topic(conn, ws, "Indexing")
    wiki.assign_claim(conn, tid, cl[0]["claim_id"])
    wiki.assign_claim(conn, tid, cl[1]["claim_id"], remove=True)
    ctx = _ctx(conn, ws, "wiki_organize")
    claims = wiki.current_claims(conn, ws)
    refs = wj._ref_map(claims)
    topics = conn.execute("SELECT * FROM topic WHERE workspace_id = %s", (ws,)).fetchall()
    excl = set(repo.get_workspace(conn, ws)["config"]["wiki_exclusions"])
    wj.apply_organization(ctx, {"topics": [{"slug": "indexing", "title": "X", "summary": "", "parent_slug": "",
                                            "claims": list(refs)}], "gaps": []}, refs, topics, excl)
    got = {str(c["claim_id"]): c["assigned_by"] for c in wiki.topic_claims(conn, tid)}
    assert got == {str(cl[0]["claim_id"]): "owner"}


def test_banner_job_retries_once_then_fails(conn, ws, monkeypatch):
    from intelligence.jobs import Interrupted
    from intelligence.jobs import wiki as wj

    claims_from_job(conn, ws)
    tid = wiki.create_topic(conn, ws, "Indexing")
    wiki.create_topic(conn, ws, "Noindex", parent_id=tid)
    calls = []

    async def fake_session(self, prompt, profile):
        calls.append(prompt)
        return _outcome(structured={"motif_brief": "", "alt": "", "svg": "<svg><text>hi</text></svg>"})

    monkeypatch.setattr(JobContext, "session", fake_session)
    with pytest.raises(Interrupted, match="rejected twice"):
        _run(wj.topic_banner, _ctx(conn, ws, "topic_banner", {"topic_id": str(tid)}))
    assert len(calls) == 2 and "previous attempt was rejected" in calls[1]


def _png(size=(1600, 400)):
    import io

    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", size, (30, 60, 120)).save(buf, "PNG")
    return buf.getvalue()


def test_raster_banner_is_painted_reencoded_and_served(conn, ws, monkeypatch):
    from fastapi.testclient import TestClient

    from intelligence import api
    from intelligence.jobs import wiki as wj
    from intelligence.services import image_render
    from tests.conftest import TEST_DSN

    monkeypatch.setenv("INTELLIGENCE_DSN", TEST_DSN)
    claims_from_job(conn, ws)
    tid = wiki.create_topic(conn, ws, "Indexing")
    assert not banner_styles.BY_KEY["van-gogh"].public()["available"]
    monkeypatch.setattr(image_render, "configured", lambda: image_render.NAME)
    assert banner_styles.BY_KEY["van-gogh"].public()["available"]
    painted = []
    monkeypatch.setattr(image_render, "render", lambda prompt, seed, w, h: painted.append(prompt) or _png((w, h)))
    prompt = "Thick impasto oil painting of a swirling night sky over rolling hills, cobalt and chrome yellow"

    async def fake_session(self, p, profile):
        assert "image model" in p and "Van Gogh" in p
        return _outcome(structured={"motif_brief": "The banner shows swirls.", "alt": "Swirling sky",
                                    "prompt": prompt})

    monkeypatch.setattr(JobContext, "session", fake_session)
    ctx = _ctx(conn, ws, "topic_banner", {"topic_id": str(tid), "style_key": "van-gogh"})
    assert _run(wj.topic_banner, ctx)[0] == "completed"
    assert painted == [prompt]
    b = wiki.get_topic(conn, tid)["banner"]
    assert b["style_key"] == "van-gogh" and b["renderer"] == "image" and b["prompt"] == prompt
    row = conn.execute("SELECT svg, image, image_type FROM topic_banner WHERE id = %s", (b["id"],)).fetchone()
    assert row["svg"] is None and row["image_type"] == "image/webp" and bytes(row["image"])[8:12] == b"WEBP"
    with TestClient(api.app) as client:
        r = client.get(f"/api/banners/{b['id']}.svg")  # the UI's address redirects to the WebP
    assert r.status_code == 200 and r.headers["content-type"] == "image/webp" and r.content[:4] == b"RIFF"
    assert r.history and r.history[0].status_code == 307


def test_raster_banner_needs_an_image_model_and_a_clean_image(conn, ws, monkeypatch):
    from intelligence.jobs import Interrupted
    from intelligence.jobs import wiki as wj
    from intelligence.services import image_render

    claims_from_job(conn, ws)
    tid = wiki.create_topic(conn, ws, "Indexing")
    with pytest.raises(Interrupted, match="needs an image model"):
        _run(wj.topic_banner, _ctx(conn, ws, "topic_banner", {"topic_id": str(tid), "style_key": "turner"}))
    with pytest.raises(image_render.RenderFailed, match="unexpected image"):
        image_render.encode(_png((512, 512)))
    with pytest.raises(image_render.RenderFailed, match="unreadable"):
        image_render.encode(b"<svg/>")
    monkeypatch.setattr(image_render, "configured", lambda: image_render.NAME)
    monkeypatch.setattr(image_render, "render", lambda prompt, seed, w, h: _png((512, 512)))
    calls = []

    async def fake_session(self, p, profile):
        calls.append(p)
        return _outcome(structured={"motif_brief": "", "alt": "", "prompt": "Luminous vortex of mist and storm " * 3})

    monkeypatch.setattr(JobContext, "session", fake_session)
    with pytest.raises(Interrupted, match="painting was rejected twice"):
        _run(wj.topic_banner, _ctx(conn, ws, "topic_banner", {"topic_id": str(tid), "style_key": "turner"}))
    assert len(calls) == 2 and "previous attempt was rejected: unexpected image" in calls[1]


def test_swatches_draw_an_owl_in_a_square_and_are_served(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    from intelligence import api
    from intelligence.jobs import wiki as wj
    from intelligence.services import image_render

    from tests.conftest import TEST_DSN

    monkeypatch.setenv("INTELLIGENCE_DSN", TEST_DSN)
    monkeypatch.setattr(banner_styles, "SWATCH_DIR", tmp_path)
    s = banner_styles.BY_KEY["bauhaus"].public()
    assert s["period"] == "Early modernism" and s["period_span"] == "1909–1945" and s["swatch"] is None
    assert banner_styles.period("cave-painting")[0] == "The ancient world"
    assert banner_styles.period("paper-cut")[0] == "Post-war to today"
    prompts, sizes = [], []

    async def session(p, profile):
        prompts.append(p)
        if "art director" in p:
            return _outcome(structured={"motif_brief": "", "alt": "", "prompt": "A large owl painted in thick "
                                        "swirling strokes of cobalt and chrome yellow on a plain ground"})
        return _outcome(structured={"motif_brief": "", "alt": "", "svg": '<svg viewBox="0 0 1600 400"><rect/>'
                                    '<circle r="9"/><path d="M0 0"/></svg>'})

    d = _run_coro(wj.draw_banner(session, lambda o: True, banner_styles.BY_KEY["bauhaus"], wj.OWL, wj.SWATCH))
    assert 'viewBox="0 0 400 400"' in d.svg and "one owl" in prompts[0] and 'viewBox="0 0 400 400"' in prompts[0]
    monkeypatch.setattr(image_render, "configured", lambda: image_render.NAME)
    monkeypatch.setattr(image_render, "render", lambda p, seed, w, h: sizes.append((w, h)) or _png((w, h)))
    d = _run_coro(wj.draw_banner(session, lambda o: True, banner_styles.BY_KEY["van-gogh"], wj.OWL, wj.SWATCH))
    assert sizes == [(400, 400)] and d.image[8:12] == b"WEBP" and "small square" in prompts[1]

    (tmp_path / "bauhaus.svg").write_text(d.svg if d.svg else '<svg viewBox="0 0 400 400"/>')
    assert banner_styles.BY_KEY["bauhaus"].public()["swatch"].startswith("/api/banner-styles/bauhaus/swatch?v=")
    with TestClient(api.app) as client:
        r = client.get("/api/banner-styles/bauhaus/swatch")
        assert r.status_code == 200 and r.headers["content-type"].startswith("image/svg+xml")
        assert client.get("/api/banner-styles/memphis/swatch").status_code == 404
        assert client.get("/api/banner-styles/..%2Fapi/swatch").status_code == 404
        styles = client.get("/api/banner-styles").json()
        assert len(styles) == 60 and styles[0]["key"] == "cave-painting"


def _run_coro(coro):
    async def go():
        return await coro
    return anyio.run(go)


def test_requested_organize_skips_the_debounce(conn, ws):
    claims_from_job(conn, ws)  # accepting claims queues a debounced organize
    assert wiki.list_wiki(conn, ws)["organize_at"] is not None
    jid = wiki.schedule_organize(conn, ws, reason="requested", actor="owner", delay=None)
    job = conn.execute("SELECT run_after <= now() AS due FROM research_job WHERE id = %s", (jid,)).fetchone()
    assert job["due"] and wiki.list_wiki(conn, ws)["organize_at"] is None


def _page(conn, ws, title, parent=None):
    return wiki.create_topic(conn, ws, title, parent_id=parent)


def test_who_gets_a_banner(conn, ws, monkeypatch):
    from intelligence.jobs import wiki as wj

    chapter = _page(conn, ws, "Industry")
    group = _page(conn, ws, "Illumina", chapter)
    leaf = _page(conn, ws, "Grail merger", group)
    lone = _page(conn, ws, "Newborn screening")
    gets = {t: outline.gets_banner(conn, t) for t in (chapter, group, leaf, lone)}
    assert gets == {chapter: True, group: True, leaf: False, lone: False}
    listed = lambda t: next(x for x in wiki.list_wiki(conn, ws)["topics"] if x["id"] == t)  # noqa: E731

    # Any other page can have one drawn, and then shows it.
    job = wiki.enqueue_banner(conn, ws, leaf)
    assert wiki.enqueue_banner(conn, ws, leaf) == job and listed(leaf)["drawing"] and not listed(group)["drawing"]

    async def fake_session(self, prompt, profile):
        return _outcome(structured={"motif_brief": "b", "alt": "a", "svg": GOOD})

    monkeypatch.setattr(JobContext, "session", fake_session)
    _run(wj.topic_banner, _ctx(conn, ws, "topic_banner", {"topic_id": str(lone), "requested": False}))
    assert listed(lone)["banner_id"] is None  # queued by the system, but the page has nothing under it
    _run(wj.topic_banner, _ctx(conn, ws, "topic_banner", {"topic_id": str(leaf), "requested": True}))
    page = wiki.get_topic(conn, leaf)
    assert page["banner"] and not page["gets_banner"] and listed(leaf)["banner_id"] == page["banner"]["id"]

    gap = conn.execute("INSERT INTO topic (workspace_id, slug, title, kind) VALUES (%s, 'gap-x', 'X', 'gap') RETURNING id",
                       (ws,)).fetchone()["id"]
    with pytest.raises(GateError, match="isn't covered"):
        wiki.enqueue_banner(conn, ws, gap)


def test_wiki_reads_like_a_book(conn, ws):
    industry = _page(conn, ws, "Industry")
    early = _page(conn, ws, "Early sequencing")
    illumina = _page(conn, ws, "Illumina", industry)
    _page(conn, ws, "Complete Genomics", industry)
    grail = _page(conn, ws, "Grail merger", illumina)
    conn.execute("UPDATE topic SET position = CASE WHEN id = %s THEN 0 ELSE 1 END WHERE id IN (%s, %s)",
                 (early, early, industry))
    got = [(t["title"], t["depth"]) for t in wiki.list_wiki(conn, ws)["topics"]]
    assert got == [("Early sequencing", 0), ("Industry", 0), ("Complete Genomics", 1), ("Illumina", 1), ("Grail merger", 2)]
    hit = wiki.list_wiki(conn, ws, "grail")["topics"]
    assert [(t["title"], t["under"], t["depth"]) for t in hit] == [("Grail merger", "Illumina", 2)]
    page = wiki.get_topic(conn, grail)
    assert [t["title"] for t in page["trail"]] == ["Industry", "Illumina"]
    assert [s["title"] for s in page["path"]["steps"]] == ["Industry", "Complete Genomics", "Illumina", "Grail merger"]


def test_tree_stays_sound(conn, ws):
    a, b, c, d = _page(conn, ws, "A"), _page(conn, ws, "B"), _page(conn, ws, "C"), _page(conn, ws, "D")
    parent = lambda t: conn.execute("SELECT parent_id FROM topic WHERE id = %s", (t,)).fetchone()["parent_id"]  # noqa: E731
    for child, up in ((b, a), (c, b), (d, c)):
        conn.execute("UPDATE topic SET parent_id = %s WHERE id = %s", (up, child))
    gap = conn.execute("INSERT INTO topic (workspace_id, slug, title, kind, parent_id) VALUES (%s,'gap-x','X','gap',%s) "
                       "RETURNING id", (ws, c)).fetchone()["id"]
    outline.tidy(conn, ws)
    assert [parent(t) for t in (a, b, c, d, gap)] == [None, a, b, b, a]
    conn.execute("UPDATE topic SET parent_id = %s WHERE id = %s", (b, a))  # a circle
    assert len(wiki.list_wiki(conn, ws)["topics"]) == 4
    outline.tidy(conn, ws)
    assert sum(parent(t) is None for t in (a, b, c, d)) == 1


def test_organize_keeps_the_order_and_three_levels(conn, ws):
    from intelligence.jobs import wiki as wj

    claims_from_job(conn, ws)
    ctx = _ctx(conn, ws, "wiki_organize")
    refs = wj._ref_map(wiki.current_claims(conn, ws))
    topic = lambda slug, up: {"slug": slug, "title": slug.title(), "summary": "", "parent_slug": up, "claims": list(refs)}  # noqa: E731
    wj.apply_organization(ctx, {"topics": [topic("zebra", ""), topic("lion", "zebra"), topic("cub", "lion"),
                                           topic("flea", "cub"), topic("ant", "")],
                                "gaps": [{"title": "Bee", "reason": "", "parent_slug": "cub"}]}, refs, [], set())
    d = wiki.list_wiki(conn, ws)
    assert [(t["title"], t["depth"]) for t in d["topics"]] == [("Zebra", 0), ("Lion", 1), ("Cub", 2), ("Flea", 2), ("Ant", 0)]
    assert d["gaps"][0]["parent_id"] == d["topics"][0]["id"]
