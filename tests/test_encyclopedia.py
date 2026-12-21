"""The encyclopedia: claim wording, PDF reading, retries, page types, redirects, the organiser, articles, the
rebuild switch and Ask over typed pages. Sessions are stubbed; the cases come from problems seen in the real wiki."""

from datetime import UTC, datetime

import anyio
import pytest
from psycopg.types.json import Jsonb

from intelligence.db import repo
from intelligence.jobs import organiser
from intelligence.jobs.context import JobContext
from intelligence.services import GateError, articles, claim_text, knowledge, pdfs
from intelligence.services import encyclopedia as enc
from tests.test_services import BUNDLE, _outcome, ws  # noqa: F401  (fixture)
from tests.test_story import client  # noqa: F401  (fixture)
from tests.test_wiki import _ctx, _run

EVIDENCE = BUNDLE["findings"][0]["evidence"]


def make_claims(conn, ws, statements, prompt="a research question"):
    job = repo.enqueue_job(conn, ws, prompt, title=prompt[:100])
    repo.stage_bundle(conn, job, ws, {"task_id": "t", "status": "completed", "findings": [
        {"statement": s, "evidence": EVIDENCE, "verification_status": "pending"} for s in statements]})
    ids = [knowledge.accept_finding(conn, f["id"])["claim_id"] for f in
           conn.execute("SELECT id FROM finding WHERE job_id = %s ORDER BY ordinal", (job,))]
    return job, ids


def subject(conn, name):
    """A second subject, as older installs had them (unify() folds them into one)."""
    wid = name.lower().replace(" ", "-")
    conn.execute("INSERT INTO workspace (id, name, kind) VALUES (%s, %s, 'other')", (wid, name))
    return wid


def topic(conn, tid):
    return conn.execute("SELECT * FROM topic WHERE id = %s", (tid,)).fetchone()


# --------------------------------------------------------------------------- claim wording

@pytest.mark.parametrize("text", [
    "Results for the 2019 vintage could not be obtained.",
    "The CIVJ page could not be accessed.",
    "No data was found on yields in Arbois.",
    "I searched three databases without success.",
    "The study is behind a paywall.",
])
def test_process_notes_are_recognised(text):
    assert claim_text.process_note(text)


@pytest.mark.parametrize("text", [
    "Vin jaune ages at least six years and three months under a veil of yeast.",
    "Domaine Tissot was founded in 1962.",
    "Unfiltered wines can look hazy.",
])
def test_facts_are_not_process_notes(text):
    assert claim_text.process_note(text) is None
    assert not claim_text.source_framed(text)


@pytest.mark.parametrize("text", [
    "Goode reports that in Coates's study, Jura wines scored higher.",
    "According to the CIVJ, vin jaune is bottled in clavelins.",
    "In his 2008 book, Coates describes the Jura's soils.",
])
def test_source_framing_is_recognised(text):
    assert claim_text.source_framed(text)


def test_publish_text_prefers_restatement_and_refuses_process_notes():
    assert knowledge.publish_text({"verdict": "supported", "restated": "Jura wines scored higher in blind tastings."},
                                  "Goode reports that in Coates's study, Jura wines scored higher.") == (
        "Jura wines scored higher in blind tastings.", "")
    assert knowledge.publish_text({"verdict": "supported"}, "Results could not be obtained.")[0] is None
    assert knowledge.publish_text({"verdict": "partially_supported", "corrected_statement": "Narrower.",
                                   "restated": "Other."})[0] == "Narrower."


# --------------------------------------------------------------------------- PDFs

def make_pdf(pages):
    """A minimal PDF with one line of text per page."""
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", None, "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for text in pages:
        stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET"
        objs.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {len(objs)} 0 R "
                    "/Resources << /Font << /F1 3 0 R >> >> >>")
        kids.append(f"{len(objs)} 0 R")
    objs[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"
    out, offsets = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{o}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += "".join(f"{o:010d} 00000 n \n" for o in offsets).encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out


def test_read_pdf_pages_and_passages():
    data = make_pdf(["Appellation rules for the Jura", "Vin jaune ages six years and three months",
                     "Clavelin bottles hold 62 cl"])
    url = "https://example.org/rules.pdf"
    pdfs._cache.pop(url, None)
    out = pdfs.read(url, pages="2", fetch=lambda u: data)
    assert "3 pages" in out and "--- page 2 ---" in out and "six years" in out and "Clavelin" not in out
    out = pdfs.read(url, query="clavelin bottles")  # cached: no fetch needed
    assert "--- page 3 ---" in out and "62 cl" in out
    assert "No passage" in pdfs.read(url, query="riesling")
    assert pdfs.read("https://example.org/x.pdf", fetch=lambda u: b"<html>").startswith("Could not read")


# --------------------------------------------------------------------------- retry instead of reject

def test_unreadable_source_is_checked_again_not_rejected(conn, ws):
    job = repo.enqueue_job(conn, ws, "jura rules")
    repo.stage_bundle(conn, job, ws, {"task_id": "t", "status": "completed", "findings": [
        {"statement": "Vin jaune ages six years and three months.", "evidence": EVIDENCE,
         "verification_status": "pending"}]})
    fid = conn.execute("SELECT id FROM finding WHERE job_id = %s", (job,)).fetchone()["id"]

    def verdict(v):
        conn.execute("UPDATE finding SET verification = %s WHERE id = %s", (Jsonb(v), fid))

    for attempt in range(knowledge.SOURCE_RETRIES):
        verdict({"verdict": "source_unavailable", "note": "PDF timed out"})
        out = knowledge.auto_publish(conn, job)
        f = conn.execute("SELECT * FROM finding WHERE id = %s", (fid,)).fetchone()
        assert out["deferred"] == 1 and f["review_status"] == "deferred" and f["source_retries"] == attempt + 1
        retries = conn.execute("SELECT * FROM research_job WHERE kind = 'verification' AND status = 'queued' "
                               "AND (input->>'retry')::boolean").fetchall()
        assert len(retries) == 1 and retries[0]["run_after"] > retries[0]["created_at"]
        assert knowledge.reopen_deferred(conn, job) == 1
        conn.execute("UPDATE research_job SET status = 'completed' WHERE id = %s", (retries[0]["id"],))
    verdict({"verdict": "source_unavailable"})
    out = knowledge.auto_publish(conn, job)  # retries used up: now it is not published
    assert out["deferred"] == 0 and out["not_published"] == 1


def test_retry_job_with_nothing_deferred_ends_quietly(conn, ws, monkeypatch):
    from intelligence.jobs import research as rj
    job = repo.enqueue_job(conn, ws, "jura rules")

    async def never(self, prompt, profile):
        raise AssertionError("no session expected")

    monkeypatch.setattr(JobContext, "session", never)
    ctx = _ctx(conn, ws, "verification", {"parent_job_id": str(job), "retry": True})
    assert _run(rj.verification, ctx) == ("completed", "nothing left to check again")


# --------------------------------------------------------------------------- page types

def test_builtin_and_proposed_types(conn, ws):
    keys = {t["key"] for t in enc.all_types(conn)}
    assert {"overview", "concept", "method", "place", "organisation", "person", "product", "event",
            "controversy"} <= keys
    assert enc.save_proposed_type(conn, {"name": "Winery", "extends": "nonsense"}) is None
    key = enc.save_proposed_type(conn, {"name": "Winery", "extends": "organisation", "purpose": "A wine estate.",
                                        "infobox": ["Founded", "Appellation", "Grapes"], "example": "example:try"})
    assert key == "winery"
    w = enc.get_type(conn, "winery")
    assert w["infobox"] == ["Founded", "Appellation", "Grapes"] and w["root"] == "organisation"
    assert w["sections"] == enc.get_type(conn, "organisation")["sections"]  # inherited
    assert "example:try" in w["blocks"] and "example:compare" not in w["blocks"]
    # Saved once: a second proposal with other fields does not change it.
    enc.save_proposed_type(conn, {"name": "Winery", "extends": "organisation", "infobox": ["Owner"]})
    assert enc.get_type(conn, "winery")["infobox"] == ["Founded", "Appellation", "Grapes"]
    with pytest.raises(GateError):
        enc.merge_types(conn, "organisation", "winery")
    p = enc.create_page(conn, ws, "Domaine Tissot", "winery")
    enc.update_type(conn, "winery", name="Wine estate")
    assert conn.execute("SELECT edited_by_owner FROM page_type WHERE key = 'winery'").fetchone()["edited_by_owner"]
    assert enc.merge_types(conn, "winery", "organisation") == 1
    assert topic(conn, p)["type_key"] == "organisation"


# --------------------------------------------------------------------------- redirects

def test_redirect_moves_everything_and_old_names_still_find_the_page(conn, ws):
    _, (c1, c2) = make_claims(conn, ws, ["AXELIOS reads 2 billion reads per run.", "AXELIOS launched in 2025."])
    keep = enc.create_page(conn, ws, "AXELIOS", "product")
    dup = enc.create_page(conn, ws, "AXELIOS sequencer", "product")
    enc.place(conn, c1, keep, section="Performance")
    enc.place(conn, c2, dup, section="Adoption", field="launched")
    conn.execute("INSERT INTO topic_progress (topic_id, learned_at) VALUES (%s, now())", (dup,))
    conn.execute("INSERT INTO topic_category (topic_id, category) VALUES (%s, 'DNA sequencers')", (dup,))
    assert enc.page_claims(conn, dup)[0]["field"] == "Launched"  # matched to the type's own spelling
    enc.redirect(conn, dup, keep, "same subject")
    assert topic(conn, dup)["status"] == "redirect" and enc.resolve(conn, dup) == keep
    assert {c["claim_id"] for c in enc.page_claims(conn, keep)} == {c1, c2}
    assert conn.execute("SELECT 1 FROM topic_progress WHERE topic_id = %s", (keep,)).fetchone()
    assert conn.execute("SELECT category FROM topic_category WHERE topic_id = %s", (keep,)).fetchone()
    assert enc.find_page(conn, "axelios-sequencer")["id"] == keep
    assert "Adoption" in [s["heading"] for s in enc.outline_of(topic(conn, keep))]
    # The owner's own placement is never overridden by the agent.
    enc.place(conn, c1, keep, section="Design", by="owner")
    assert not enc.place(conn, c1, keep, section="Elsewhere")


def test_candidates_cross_subjects_and_names(conn, ws):
    wine = subject(conn, "Wine regions")
    jura = enc.create_page(conn, wine, "Jura wine", "place", summary="Wine from the Jura mountains of France")
    enc.create_page(conn, ws, "Product structured data", "method", summary="Schema markup for product pages")
    found = enc.candidates(conn, ["Vin jaune is the signature wine of the Jura wine region."], k=1)[0]
    assert found[0] == jura


# --------------------------------------------------------------------------- the organiser (real problems)

def _stub(monkeypatch, plans, prompts=None):
    async def fake(self, prompt, profile):
        if prompts is not None:
            prompts.append((profile.name, prompt))
        return _outcome(structured=plans[profile.name] if isinstance(plans, dict) else plans.pop(0))
    monkeypatch.setattr(JobContext, "session", fake)


def test_coates_claims_land_on_the_subject_page(conn, ws, monkeypatch):
    """A claim framed around a study ("Goode reports that in Coates's study…") goes to the wines' page, not to a page
    for the study; the page the research started from is offered first."""
    wine = subject(conn, "Wine regions")
    jura = enc.create_page(conn, wine, "Jura wine", "place", summary="Wine from the Jura")
    job = repo.enqueue_job(conn, wine, "What makes Jura wines distinctive?", kind="research",
                           input={"topic_id": str(jura)})
    repo.stage_bundle(conn, job, wine, {"task_id": "t", "status": "completed", "findings": [
        {"statement": "Goode reports that in Coates's study, oxidative Jura whites aged longest.",
         "evidence": EVIDENCE, "verification_status": "pending"}]})
    fid = conn.execute("SELECT id FROM finding WHERE job_id = %s", (job,)).fetchone()["id"]
    conn.execute("UPDATE finding SET verification = %s WHERE id = %s", (Jsonb({
        "verdict": "supported", "restated": "Oxidative Jura whites age longer than topped-up ones."}), fid))
    knowledge.auto_publish(conn, job)
    claim = enc.unplaced(conn)[0]
    assert claim["statement"] == "Oxidative Jura whites age longer than topped-up ones."
    assert claim["run_topic"] == str(jura)

    prompts = []
    _stub(monkeypatch, {"organise_place": {"placements": [
        {"claim": "c1", "page": "jura-wine", "section": "Wine styles", "field": "", "also": []}],
        "new_pages": [], "new_types": []}}, prompts)
    out = anyio.run(organiser.place, _ctx(conn, wine, "wiki_organize"), [claim], "live")
    assert out["placed"] == 1 and out["new_pages"] == 0
    assert "jura-wine" in prompts[0][1] and "not on a page for the study" in prompts[0][1]
    assert enc.page_claims(conn, jura)[0]["section"] == "Wine styles"


def test_axelios_duplicates_become_one_page(conn, ws):
    _, ids = make_claims(conn, ws, [f"AXELIOS fact {i}." for i in range(4)])
    pages = [enc.create_page(conn, ws, t, "product") for t in
             ("AXELIOS", "AXELIOS sequencer", "AXELIOS launch", "AXELIOS pricing")]
    for c, p in zip(ids, pages):
        enc.place(conn, c, p)
    conn.execute("UPDATE topic SET edited_by_owner = true WHERE id = %s", (pages[3],))
    out = organiser.apply_shape(conn, {"duplicates": [{"pages": ["axelios-sequencer", "axelios-launch",
                                                                 "axelios-pricing"], "keep": "axelios"}]},
                                "live", {}, ws)
    assert out["tally"]["duplicates"] == 2
    assert {c["claim_id"] for c in enc.page_claims(conn, pages[0])} == set(ids[:3])
    assert topic(conn, pages[3])["status"] == "live"  # the owner's page is left alone
    assert [p["title"] for p in enc.pages(conn)] == ["AXELIOS", "AXELIOS pricing"]


def test_a_broader_wine_page_sits_above_pages_from_two_subjects(conn, ws):
    regions, tasting = subject(conn, "Wine regions"), subject(conn, "Wine tasting")
    jura = enc.create_page(conn, regions, "Jura wine", "place")
    sensory = enc.create_page(conn, tasting, "Wine tasting", "method")
    out = organiser.apply_shape(conn, {"broader": [{"title": "Wine", "type": "overview", "summary": "Wine",
                                                    "parent": "", "children": ["jura-wine", "wine-tasting"]}],
                                       "gaps": [{"title": "Champagne", "reason": "no claims", "page": "wine"}]},
                                "live", {}, ws)
    top = enc.find_page(conn, "Wine")
    assert top["type_key"] == "overview" and out["tally"]["broader"] == 1
    assert topic(conn, jura)["parent_id"] == top["id"] == topic(conn, sensory)["parent_id"]
    assert [s["page_id"] for s in enc.outline_of(top)] == [str(jura), str(sensory)]
    gap = conn.execute("SELECT * FROM topic WHERE kind = 'gap'").fetchone()
    assert gap["title"] == "Champagne" and gap["parent_id"] == top["id"]
    # Gaps are stable: proposing it again adds nothing; covering it removes it.
    again = organiser.apply_shape(conn, {"gaps": [{"title": "champagne", "reason": "x", "page": "wine"}]},
                                  "live", {}, ws)
    assert "gaps" not in again["tally"] or again["tally"]["gaps"] == 0
    organiser.apply_shape(conn, {"filled_gaps": ["Champagne"]}, "live", {}, ws)
    assert conn.execute("SELECT count(*) n FROM topic WHERE kind = 'gap'").fetchone()["n"] == 0


def test_the_top_level_is_regrouped_as_a_whole(conn, ws, monkeypatch):
    """Shape sees one branch at a time, so "Wine" stood beside "Jura wine" and "Rioja (wine)". The top-level step
    sees them together; moves that would go too deep, or under a page's own branch, are refused."""
    regions, tasting = subject(conn, "Wine regions"), subject(conn, "Wine tasting")
    wine = enc.create_page(conn, tasting, "Wine", "overview")
    sensory = enc.create_page(conn, tasting, "Wine tasting", "overview", parent_id=wine)
    jura = enc.create_page(conn, regions, "Jura wine", "place")
    rioja = enc.create_page(conn, regions, "Rioja (wine)", "place")
    quantum = enc.create_page(conn, regions, "Quantum mechanics", "concept")
    deep = enc.create_page(conn, regions, "Champagne (wine region)", "place")
    up = deep
    for i in range(4):  # Champagne › … four levels: it cannot go two levels further down
        up = enc.create_page(conn, regions, f"Level {i}", "concept", parent_id=up)
    prompts = []
    _stub(monkeypatch, {"organise_top": {
        "broader": [{"title": "Wine regions", "type": "overview", "summary": "Where wine is made", "parent": "wine",
                     "children": ["jura-wine", "rioja-wine", "champagne-wine-region", "wine-tasting"],
                     "reason": "regions"}],
        "move": [{"page": "wine", "parent": "wine-tasting", "reason": "a circle"},
                 {"page": "quantum-mechanics", "parent": "", "reason": "stays"}]}}, prompts)
    ctx = _ctx(conn, ws, "wiki_organize")
    out = anyio.run(organiser.top, ctx, "live")
    assert prompts[0][0] == "organise_top" and "[jura-wine] Jura wine" in prompts[0][1]
    assert "4 pages under it, 4 levels below" in prompts[0][1]
    assert "1 page under it, 1 level below" in prompts[0][1]
    group = enc.find_page(conn, "Wine regions")
    assert group["parent_id"] == wine
    assert topic(conn, jura)["parent_id"] == group["id"] == topic(conn, rioja)["parent_id"]
    assert topic(conn, deep)["parent_id"] is None  # too deep: Wine › Wine regions › Champagne › 4 more levels
    assert topic(conn, sensory)["parent_id"] == wine  # not a top-level page, so the step leaves it alone
    assert topic(conn, wine)["parent_id"] is None and topic(conn, quantum)["parent_id"] is None
    assert [s["page_id"] for s in enc.outline_of(group)] == [str(jura), str(rioja)]
    assert str(group["id"]) in [s["page_id"] for s in enc.outline_of(topic(conn, wine))]
    assert out["tally"] == {"broader": 1} and str(jura) not in out["roots"]
    # Unchanged top level: no second look. A new top-level page: a new look.
    repo.update_job(conn, ctx.id, status="completed", output={"top": out}, finished_at=datetime.now(UTC))
    assert anyio.run(organiser.top, ctx, "live")["skipped"]
    enc.create_page(conn, regions, "Burgundy wine", "place")
    _stub(monkeypatch, {"organise_top": {"broader": [], "move": [
        {"page": "burgundy-wine", "parent": "wine-regions", "reason": "a region"}]}})
    again = anyio.run(organiser.top, ctx, "live")
    assert again["tally"] == {"move": 1}
    assert enc.find_page(conn, "Burgundy wine")["parent_id"] == group["id"]
    assert "Burgundy wine" in [s["heading"] for s in enc.outline_of(topic(conn, group["id"]))]


def test_the_top_level_becomes_broad_areas(conn, ws, monkeypatch):
    """Chapters were whatever research started from: "Wine" beside one space mission. The top-level step files them
    under broad areas, which may start with one page, renames a page named after one aspect of its subject, and
    looks again once when its rules change, even though the top level itself has not."""
    s = subject(conn, "Mixed")
    wine = enc.create_page(conn, s, "Wine", "overview")
    for i in range(4):  # Wine is already five levels deep: an area above it makes six
        enc.create_page(conn, s, f"Wine level {i}", "concept", parent_id=wine if i == 0 else last)
        last = enc.find_page(conn, f"Wine level {i}")["id"]
    seo = enc.create_page(conn, s, "Product structured data", "method")
    dna = enc.create_page(conn, s, "History of DNA sequencing", "overview")
    enc.create_page(conn, s, "Sanger sequencing", "method", parent_id=dna)
    maths = enc.create_page(conn, s, "Mathematics", "overview")
    loose = enc.create_page(conn, s, "Rodent Research-1", "event")  # left alone by the first look
    prompts = []
    _stub(monkeypatch, {"organise_top": {
        "areas": [{"title": "Food and drink", "summary": "What we eat and drink", "children": ["wine"], "reason": "r"},
                  {"title": "Technology", "summary": "Applied science", "children": [], "reason": "r"},
                  {"title": "Life sciences", "summary": "Living things", "children": ["history-of-dna-sequencing"],
                   "reason": "r"},
                  {"title": "Mathematics", "summary": "Numbers and structure", "children": [], "reason": "r"}],
        "broader": [{"title": "Search engine optimisation", "type": "overview", "summary": "Being found",
                     "parent": "Technology", "children": ["product-structured-data"], "reason": "r"}],
        "move": [],
        "rename": [{"page": "history-of-dna-sequencing", "title": "DNA sequencing", "reason": "covers it all"}]}},
        prompts)
    ctx = _ctx(conn, ws, "wiki_organize")
    out = anyio.run(organiser.top, ctx, "live")
    assert "broad areas of knowledge" in prompts[0][1]
    food, life = enc.find_page(conn, "Food and drink"), enc.find_page(conn, "Life sciences")
    assert food["parent_id"] is None and topic(conn, wine)["parent_id"] == food["id"]
    assert topic(conn, dna)["title"] == "DNA sequencing" and topic(conn, dna)["parent_id"] == life["id"]
    tech, group = enc.find_page(conn, "Technology"), enc.find_page(conn, "Search engine optimisation")
    assert tech["parent_id"] is None and group["parent_id"] == tech["id"] and topic(conn, seo)["parent_id"] == group["id"]
    assert topic(conn, maths)["parent_id"] is None and enc.find_page(conn, "Mathematics")["id"] == maths
    assert out["v"] == organiser.TOP_VERSION and out["renamed"][0]["title"] == "DNA sequencing"
    # The same top level under the same rules: no second look; under older rules: one more look.
    repo.update_job(conn, ctx.id, status="completed", output={"top": out}, finished_at=datetime.now(UTC))
    assert anyio.run(organiser.top, ctx, "live")["skipped"]
    conn.execute("UPDATE research_job SET output = jsonb_set(output, '{top,v}', '1') WHERE id = %s", (ctx.id,))
    _stub(monkeypatch, {"organise_top": {"areas": [
        {"title": "Life sciences", "summary": "Living things", "children": ["rodent-research-1"], "reason": "r"}]}})
    again = anyio.run(organiser.top, ctx, "live")
    assert "skipped" not in again and topic(conn, loose)["parent_id"] == life["id"]


def test_a_subject_book_opens_on_its_main_pages(conn, ws):
    """With "Wine" above "Jura wine", a subject on wine regions still has Jura wine as its chapter, not one chapter
    called Wine; the whole encyclopedia shows the real tree."""
    from intelligence.services import wiki
    regions, tasting = subject(conn, "Wine regions"), subject(conn, "Wine tasting")
    wine = enc.create_page(conn, tasting, "Wine", "overview")
    group = enc.create_page(conn, tasting, "Wine regions", "overview", parent_id=wine)
    jura = enc.create_page(conn, regions, "Jura wine", "place", parent_id=group)
    tissot = enc.create_page(conn, regions, "Domaine Tissot", "organisation", parent_id=jura)
    feel = enc.create_page(conn, tasting, "Wine mouthfeel", "concept", parent_id=wine)
    _, (c1,) = make_claims(conn, regions, ["Domaine Tissot was founded in 1962."])
    _, (c2,) = make_claims(conn, tasting, ["Mouthfeel covers texture and astringency."])
    enc.place(conn, c1, tissot)
    enc.place(conn, c2, feel)
    enc.set_subject_main(conn, regions, jura)
    book = {t["title"]: t["depth"] for t in wiki.list_encyclopedia(conn, regions)["topics"]}
    assert book == {"Jura wine": 0, "Domaine Tissot": 1}
    book = {t["title"]: t["depth"] for t in wiki.list_encyclopedia(conn, tasting)["topics"]}
    assert book == {"Wine": 0, "Wine mouthfeel": 1}
    whole = {t["title"]: t["depth"] for t in wiki.list_encyclopedia(conn, regions, everything=True)["topics"]}
    assert whole == {"Wine": 0, "Wine regions": 1, "Jura wine": 2, "Domaine Tissot": 3, "Wine mouthfeel": 1}


def test_a_winery_gets_the_winery_type(conn, ws, monkeypatch):
    wine = subject(conn, "Wine regions")
    enc.create_page(conn, wine, "Jura wine", "place")
    _, (c1,) = make_claims(conn, wine, ["Domaine Tissot was founded in 1962 in Arbois."])
    _stub(monkeypatch, {"organise_place": {
        "placements": [{"claim": "c1", "page": "Domaine Tissot", "section": "History", "field": "Founded",
                        "also": [{"page": "jura-wine", "section": "Producers"}]}],
        "new_pages": [{"title": "Domaine Tissot", "type": "Winery", "parent": "jura-wine",
                       "summary": "A biodynamic estate in Arbois", "sections": [], "reason": "a producer"}],
        "new_types": [{"name": "Winery", "extends": "organisation", "purpose": "A wine estate",
                       "infobox": ["Founded", "Appellation", "Grapes"], "sections": [], "example": "example:try"}]}})
    out = anyio.run(organiser.place, _ctx(conn, wine, "wiki_organize"), enc.unplaced(conn), "live")
    assert out == {"placed": 1, "also": 1, "new_pages": 1, "left": 0, "batches": 1}
    tissot = enc.find_page(conn, "Domaine Tissot")
    assert tissot["type_key"] == "winery" and tissot["parent_id"] == enc.find_page(conn, "jura-wine")["id"]
    c = enc.page_claims(conn, tissot["id"])[0]
    assert (c["section"], c["field"]) == ("History", "Founded")
    jura = enc.find_page(conn, "jura-wine")
    assert enc.page_claims(conn, jura["id"])[0]["section"] == "Producers"


def test_spin_out_keeps_a_summary_section(conn, ws):
    wine = subject(conn, "Wine regions")
    jura = enc.create_page(conn, wine, "Jura wine", "place")
    _, (c1, c2) = make_claims(conn, wine, ["Tissot farms biodynamically.", "Jura has 2,000 ha of vines."])
    enc.place(conn, c1, jura, section="Domaine Tissot")
    enc.place(conn, c2, jura, section="Geography")
    organiser.apply_shape(conn, {"spin_out": [{"page": "jura-wine", "section": "Domaine Tissot",
                                               "title": "Domaine Tissot", "type": "organisation"}]}, "live", {}, ws)
    tissot = enc.find_page(conn, "Domaine Tissot")
    assert tissot["parent_id"] == jura and [c["claim_id"] for c in enc.page_claims(conn, tissot["id"])] == [c1]
    sec = next(s for s in enc.outline_of(topic(conn, jura)) if s["heading"] == "Domaine Tissot")
    assert sec["page_id"] == str(tissot["id"])


# --------------------------------------------------------------------------- articles

def test_article_has_main_article_links_fact_box_and_unchecked_fields(conn, ws):
    wine = subject(conn, "Wine regions")
    jura = enc.create_page(conn, wine, "Jura wine", "place", headings=["Geography", "Producers"])
    tissot = enc.create_page(conn, wine, "Domaine Tissot", "organisation", parent_id=jura)
    enc.ensure_section(conn, jura, "Producers", page_id=tissot)
    _, (c1, c2, c3) = make_claims(conn, wine, ["The Jura lies between Burgundy and Switzerland.",
                                               "Jura has about 2,000 ha of vines.",
                                               "Domaine Tissot was founded in 1962."])
    enc.place(conn, c1, jura, section="Geography", field="Location")
    enc.place(conn, c2, jura, section="Geography", field="Area")
    enc.place(conn, c3, tissot, section="History", field="Founded")
    b = articles.build(conn, jura)
    assert len(b["claims"]) == 3 and b["claims"][2]["summary_of"] == "Domaine Tissot"
    assert "domaine-tissot" in b["slugs"] and "key claim of the subpage Domaine Tissot" in b["claims_text"]
    raw = {"lede": "Wine from the [[domaine-tissot|Jura's]] hills [1].", "level": 2, "minutes": 5,
           "prerequisites": [], "goals": [], "idea_md": "",
           "sections": [{"heading": "Geography", "body_md": "Between Burgundy and Switzerland [1], 2,000 ha [2]."}],
           "infobox": [{"field": "location", "value_md": "East of Burgundy [1]"},
                       {"field": "Founded", "value_md": "not a place field [3]"}],
           "example": {"kind": "compare", "title": "Compare", "content": "| a | b |"},
           "misconceptions": [{"section": "Geography", "belief": "Jura is in Switzerland", "fact_md": "France [1]",
                               "why": "the name"}],
           "pitfalls": [], "questions": [], "cheatsheet": [], "open_questions": [],
           "not_yet_checked": [{"question": "What grapes are grown?", "field": ""}], "disputes": [],
           "see_also": ["domaine-tissot", "unknown-page"]}
    lede, body, lesson, research = articles.clean(raw, b)
    assert f"(wiki:{tissot})" in lede and "[[" not in lede
    assert body.index("## Geography") < body.index("## Producers")
    assert f"Main article: [Domaine Tissot](wiki:{tissot})" in body  # the writer skipped it; it is kept anyway
    assert lesson["infobox"] == [{"field": "Location", "value_md": "East of Burgundy [1]"}]
    unchecked = {x["field"] for x in lesson["not_yet_checked"]}
    assert {"Area", "Climate", "Known for"} <= unchecked and "Location" not in unchecked
    assert lesson["example"]["kind"] == "compare" and lesson["misconceptions"][0]["section"] == "Geography"
    assert lesson["see_also"] == [{"id": str(tissot), "title": "Domaine Tissot"}]
    assert "What grapes are grown?" in research and lesson["v"] == 2
    articles.save(conn, jura, b, lede, body, lesson, research)
    assert not articles.needs_update(conn, jura)
    assert conn.execute("SELECT 1 FROM topic_link WHERE from_id = %s AND to_id = %s", (jura, tissot)).fetchone()


def test_an_overview_is_written_from_the_pages_further_down(conn, ws):
    """"Wine" summarises "Wine tasting", which holds no claims itself; its pages do. Wine is written from their key
    claims, and its page says so, instead of offering nothing to write from."""
    from intelligence.services import wiki
    tasting = subject(conn, "Wine tasting")
    wine = enc.create_page(conn, tasting, "Wine", "overview")
    sensory = enc.create_page(conn, tasting, "Wine tasting", "overview", parent_id=wine)
    enc.ensure_section(conn, wine, "Wine tasting", page_id=sensory)
    feel = enc.create_page(conn, tasting, "Wine mouthfeel", "concept", parent_id=sensory)
    enc.ensure_section(conn, sensory, "Wine mouthfeel", page_id=feel)
    _, ids = make_claims(conn, tasting, [f"Mouthfeel fact {i}." for i in range(6)])
    for c in ids:
        enc.place(conn, c, feel)
    got = articles.article_claims(conn, wine)
    assert len(got) == articles.SUMMARY_CLAIMS and {c["summary_of"] for c in got} == {"Wine tasting"}
    assert articles.needs_update(conn, wine) and articles.build(conn, wine) is not None
    view = wiki.get_topic(conn, wine)
    assert view["claims"] == [] and view["encyclopedia"]["writable_claims"] == articles.SUMMARY_CLAIMS
    assert view["encyclopedia"]["children"][0]["pages_under"] == 1


# --------------------------------------------------------------------------- the rebuild switch

def test_switch_redirects_old_pages_to_where_their_claims_went(conn, ws):
    from intelligence.jobs import rebuild
    from intelligence.services import wiki
    _, (c1, c2) = make_claims(conn, ws, ["Noindex keeps a page out.", "Canonicals pick one URL."])
    old = wiki.create_topic(conn, ws, "Indexing")
    wiki.assign_claim(conn, old, c1)
    wiki.assign_claim(conn, old, c2)
    draft = enc.create_page(conn, ws, "Indexing", "concept", status="draft")
    other = enc.create_page(conn, ws, "Canonical URLs", "concept", status="draft")
    enc.place(conn, c1, draft)
    enc.place(conn, c2, draft)
    enc.place(conn, c2, other)
    assert [p["id"] for p in enc.pages(conn)] == []  # drafts are invisible until the switch
    out = rebuild.switch(conn)
    assert out == {"live": 2, "redirects": 1, "matched_by_title": 0}
    assert topic(conn, old)["status"] == "redirect" and topic(conn, old)["redirect_to"] == draft
    assert not conn.execute("SELECT 1 FROM claim_topic WHERE topic_id = %s", (old,)).fetchone()
    page = wiki.get_topic(conn, old)
    assert page["redirect"]["to"] == draft or str(page["redirect"]["to"]) == str(draft)


# --------------------------------------------------------------------------- Ask

def test_ask_sees_live_pages_and_fact_boxes_only(conn, ws):
    from intelligence.jobs import ask_api
    wine = subject(conn, "Wine regions")
    _, (c1,) = make_claims(conn, wine, ["Domaine Tissot was founded in 1962."])
    live = enc.create_page(conn, wine, "Domaine Tissot", "organisation")
    draft = enc.create_page(conn, wine, "Tissot (draft)", "organisation", status="draft")
    enc.place(conn, c1, live, field="Founded")
    enc.place(conn, c1, draft)
    k = ask_api.Knowledge(conn)
    assert str(live) in k.by_id and str(draft) not in k.by_id
    shown = set()
    text, err = ask_api.run_tool(conn, k, "fact", {"page": ask_api.page_ref(live), "field": "founded"}, shown)
    assert not err and "1962" in text and str(c1) in shown
    text, err = ask_api.run_tool(conn, k, "fact", {"page": ask_api.page_ref(live), "field": "Size"}, shown)
    assert not err and "Fields with claims: Founded" in text
    assert "Fact box: Founded" in "\n".join(k.about_lines(k.by_id[str(live)]))


def test_eval_grading_and_mcnemar():
    from intelligence.jobs.ask_eval import graded, mcnemar
    item = {"kind": "fact", "gold_claims": ["a"]}
    assert graded(item, {"answerable": "yes"}, {"a"}) and not graded(item, {"answerable": "yes"}, {"b"})
    assert graded({"kind": "unanswerable", "gold_claims": []}, {"answerable": "no"}, set())
    assert graded({"kind": "broad", "gold_claims": []}, {"answerable": "partly"}, set())
    a = {str(i): True for i in range(20)}
    b = {str(i): i < 8 for i in range(20)}
    r = mcnemar(a, b)
    assert r["only_first"] == 12 and r["only_second"] == 0 and r["p"] < 0.01 and not r["tie"]
    assert mcnemar(a, a)["tie"]


# --------------------------------------------------------------------------- the API

def test_encyclopedia_routes(client, conn):
    ws = "ecommerce-seo"
    wine = subject(conn, "Wine regions")
    _, (c1,) = make_claims(conn, wine, ["Domaine Tissot was founded in 1962."])
    _, (c2,) = make_claims(conn, ws, ["Noindex keeps a page out."])
    jura = enc.create_page(conn, wine, "Jura wine", "place")
    tissot = enc.create_page(conn, wine, "Domaine Tissot", "organisation", parent_id=jura)
    seo = enc.create_page(conn, ws, "Indexing", "concept")
    enc.place(conn, c1, tissot, section="History", field="Founded")
    enc.place(conn, c2, seo)
    enc.set_subject_main(conn, wine, jura)
    mine = client.get(f"/api/workspaces/{wine}/wiki").json()
    assert mine["encyclopedia"] and [t["title"] for t in mine["topics"]] == ["Jura wine", "Domaine Tissot"]
    assert mine["topics"][0]["main"] and mine["topics"][1]["type_name"] == "Organisation"
    everything = client.get(f"/api/workspaces/{wine}/wiki", params={"all": True}).json()
    assert {t["title"] for t in everything["topics"]} == {"Jura wine", "Domaine Tissot", "Indexing"}
    found = client.get(f"/api/workspaces/{ws}/wiki", params={"q": "Tissot"}).json()
    assert [t["title"] for t in found["topics"]] == ["Domaine Tissot"] and not found["topics"][0]["mine"]

    page = client.get(f"/api/topics/{tissot}").json()
    assert page["encyclopedia"]["type"]["key"] == "organisation"
    assert page["encyclopedia"]["fields"] == [{"field": "Founded", "claim_id": str(c1)}]
    assert client.get(f"/api/topics/{jura}").json()["encyclopedia"]["children"][0]["title"] == "Domaine Tissot"

    dup = enc.create_page(conn, wine, "Tissot", "organisation")
    enc.redirect(conn, dup, tissot, "same subject")
    r = client.get(f"/api/topics/{dup}").json()
    assert r["redirect"]["title"] == "Domaine Tissot" and str(r["redirect"]["to"]) == str(tissot)

    types = client.get("/api/page-types").json()
    org = next(t for t in types["types"] if t["key"] == "organisation")
    assert {p["title"] for p in org["pages"]} == {"Domaine Tissot"} and "idea" in types["blocks"]
    assert client.patch("/api/page-types/organisation", json={"name": "Organization"}).status_code == 200
    assert client.post("/api/page-types/organisation/merge", json={"into": "concept"}).status_code >= 400
    st = client.get("/api/encyclopedia").json()
    assert st["pages"]["live"] == 3 and st["pages"]["redirect"] == 1 and st["rebuild"] is None
    job = client.post("/api/encyclopedia/rebuild").json()["job_id"]
    assert client.post("/api/encyclopedia/rebuild").json()["job_id"] == job  # one at a time


def test_a_gap_shows_the_research_started_for_it(client, conn):
    ws = "ecommerce-seo"
    conn.execute("""INSERT INTO topic (workspace_id, slug, title, kind, gap_reason)
                    VALUES (%s, 'gap-dosage', 'Champagne Dosage Categories', 'gap', 'bands never defined'),
                           (%s, 'gap-terroir', 'Champagne Terroir', 'gap', 'no soils')""", (ws, ws))
    gaps = {g["title"]: g for g in client.get(f"/api/workspaces/{ws}/wiki").json()["gaps"]}
    assert gaps["Champagne Dosage Categories"]["research"] is None
    # Started the old way, from the index (a plain run with the gap's prompt) ...
    old = client.post(f"/api/workspaces/{ws}/jobs", json={
        "prompt": "Research: Champagne Dosage Categories. bands never defined", "mode": "auto"}).json()["id"]
    # ... and the new way, linked to the gap.
    tid = str(gaps["Champagne Terroir"]["id"])
    new = client.post(f"/api/topics/{tid}/research", json={"question": "Champagne Terroir. no soils"}).json()["id"]
    gaps = {g["title"]: g for g in client.get(f"/api/workspaces/{ws}/wiki").json()["gaps"]}
    assert gaps["Champagne Dosage Categories"]["research"]["id"] == old
    assert gaps["Champagne Terroir"]["research"] == {**gaps["Champagne Terroir"]["research"], "id": new, "status": "queued",
                                                     "pending": 0, "published": 0}
    assert client.get(f"/api/topics/{tid}").json()["gap_research"]["id"] == new
    conn.execute("UPDATE research_job SET status = 'cancelled' WHERE id = %s", (old,))
    gaps = {g["title"]: g for g in client.get(f"/api/workspaces/{ws}/wiki").json()["gaps"]}
    assert gaps["Champagne Dosage Categories"]["research"] is None  # a cancelled run offers the button again


def test_rebuild_snapshots_the_database_first(conn, tmp_path, monkeypatch):
    from intelligence.jobs import rebuild
    from tests.conftest import TEST_DSN
    monkeypatch.setattr(rebuild, "BACKUP_DIR", tmp_path)
    path = rebuild.snapshot(TEST_DSN)
    assert path.startswith(str(tmp_path)) and path.endswith(".dump")
    assert (tmp_path / path.rsplit("/", 1)[1]).stat().st_size > 1000
