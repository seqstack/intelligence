"""Verification decides what is published; lessons are fact-checked against their claims before they go live."""

from psycopg.types.json import Jsonb

from intelligence.db import repo
from intelligence.services import inbox, knowledge, lessons, wiki
from tests.test_lessons import RAW, _lesson_topic
from tests.test_services import BUNDLE, _outcome, ws  # noqa: F401  (fixture)
from tests.test_wiki import _ctx, _run

EVIDENCE = BUNDLE["findings"][0]["evidence"]


def _job_with_findings(conn, ws, verdicts):
    """One staged finding per (statement, verification or None, has_evidence)."""
    job = repo.enqueue_job(conn, ws, "deep dive")
    repo.stage_bundle(conn, job, ws, {"task_id": "t", "status": "completed", "findings": [
        {"statement": s, "evidence": EVIDENCE if ev else [], "verification_status": "pending"}
        for s, _, ev in verdicts]})
    ids = [r["id"] for r in conn.execute("SELECT id FROM finding WHERE job_id = %s ORDER BY ordinal", (job,))]
    for fid, (_, v, _) in zip(ids, verdicts):
        if v is not None:
            conn.execute("UPDATE finding SET verification = %s WHERE id = %s", (Jsonb(v), fid))
    return job, ids


def _finding(conn, fid):
    return conn.execute("SELECT * FROM finding WHERE id = %s", (fid,)).fetchone()


def test_verdict_decides_what_is_published(conn, ws):
    job, ids = _job_with_findings(conn, ws, [
        ("Noindex keeps a page out.", {"verdict": "supported"}, True),
        ("Offers are always required.", {"verdict": "partially_supported",
                                         "corrected_statement": "Offers are one of three options."}, True),
        ("Partly true, no rewording.", {"verdict": "partially_supported", "corrected_statement": ""}, True),
        ("The sky is green.", {"verdict": "contradicted", "note": "source says blue"}, True),
        ("Supported but no evidence.", {"verdict": "supported"}, False),
        ("Not checked yet.", None, True),
    ])
    out = knowledge.auto_publish(conn, job)
    assert (out["published"], out["not_published"], out["left_for_owner"]) == (2, 3, 1)

    statements = {c["statement"] for c in wiki.current_claims(conn, ws)}
    assert statements == {"Noindex keeps a page out.", "Offers are one of three options."}
    f = [_finding(conn, i) for i in ids]
    assert [x["review_status"] for x in f] == ["accepted", "accepted", "rejected", "rejected", "rejected", "staged"]
    assert f[3]["review_note"].startswith("not published: contradicted (source says blue")
    assert "evidence" in f[4]["review_note"]
    reviewers = {r["reviewer"] for r in conn.execute("SELECT reviewer FROM review WHERE object_type = 'finding'")}
    assert reviewers == {"verifier"}
    # The unpublished ones are offered to the organiser as research leads, never as knowledge.
    from intelligence.jobs.wiki import unconfirmed_findings
    assert {u["statement"] for u in unconfirmed_findings(conn, ws)} == {
        "Partly true, no rewording.", "The sky is green.", "Supported but no evidence."}


def test_verification_job_publishes_and_skips_the_inbox(conn, ws, monkeypatch):
    from intelligence.jobs import research as rj
    from intelligence.jobs.context import JobContext

    job, ids = _job_with_findings(conn, ws, [("Noindex keeps a page out.", None, True),
                                             ("Made-up fact.", None, True)])
    repo.update_job(conn, job, status="verifying")

    async def fake(self, prompt, profile):
        return _outcome(structured={"verdicts": [
            {"finding_id": str(ids[0]), "verdict": "supported", "note": "", "corrected_statement": "",
             "source_types": [], "retraction_or_withdrawal_found": False},
            {"finding_id": str(ids[1]), "verdict": "unsupported", "note": "not in source", "corrected_statement": "",
             "source_types": [], "retraction_or_withdrawal_found": False}]})

    monkeypatch.setattr(JobContext, "session", fake)
    assert _run(rj.verification, _ctx(conn, ws, "verification", {"parent_job_id": str(job)}))[0] == "completed"
    parent = repo.get_job(conn, job)
    assert parent["status"] == "published" and "published 1, not published 1" in parent["status_reason"]
    assert not [i for i in inbox.list_open(conn, ws) if i["kind"] == "findings"]


def test_owner_can_switch_back_to_manual_review(conn, ws, monkeypatch):
    from intelligence.jobs import research as rj
    from intelligence.jobs.context import JobContext

    conn.execute("UPDATE workspace SET config = config || '{\"auto_publish\": false}' WHERE id = %s", (ws,))
    job, ids = _job_with_findings(conn, ws, [("Noindex keeps a page out.", None, True)])
    repo.update_job(conn, job, status="verifying")

    async def fake(self, prompt, profile):
        return _outcome(structured={"verdicts": [{"finding_id": str(ids[0]), "verdict": "supported", "note": "",
                                                  "corrected_statement": "", "source_types": [],
                                                  "retraction_or_withdrawal_found": False}]})

    monkeypatch.setattr(JobContext, "session", fake)
    _run(rj.verification, _ctx(conn, ws, "verification", {"parent_job_id": str(job)}))
    assert repo.get_job(conn, job)["status"] == "review_ready"
    assert _finding(conn, ids[0])["review_status"] == "staged"
    assert [i for i in inbox.list_open(conn, ws) if i["kind"] == "findings"]


def test_apply_check_fixes_removes_and_flags():
    lesson = lessons.clean_lesson(RAW, 2, {})
    body = "## How\nNoindex excludes [1]. Offers are needed on every page [2]. Prices drop at night."
    issues = [
        {"quote": "Offers are needed on every page [2].", "problem": "misstates_claim",
         "explanation": "claim 2 lists offers as one option", "replacement": "Offers are one option [2][9]."},
        {"quote": "Prices drop at night.", "problem": "new_fact", "explanation": "no claim", "replacement": ""},
        {"quote": "Noindex keeps pages out [1].", "problem": "misstates_claim", "explanation": "too strong",
         "replacement": "Noindex can keep pages out [1]."},  # in idea_md, not the body
        {"quote": "This sentence is not in the lesson.", "problem": "new_fact", "explanation": "x", "replacement": ""},
    ]
    lede, new_body, new_lesson, rec = lessons.apply_check("Pages get indexed.", body, lesson, issues, 2)
    assert new_body == "## How\nNoindex excludes [1]. Offers are one option [2]."
    assert new_lesson["idea_md"].startswith("Noindex can keep pages out [1].")
    assert rec["issues"] == 4 and len(rec["fixed"]) == 3
    assert rec["unresolved"][0]["quote"] == "This sentence is not in the lesson."


def test_a_quote_copied_with_its_brackets_or_label_still_applies():
    """The checker reads a misconception's parts as labelled lines and sometimes copies the label or brackets too."""
    from intelligence.services import articles
    lesson = {"misconceptions": [{"section": "", "belief": "Top Rioja means new barrels.",
                                  "fact_md": "One Gran Reserva used barrels averaging four years old [1].",
                                  "why": "In many regions, prestige wines are linked with new oak."}]}
    text = articles.check_text("Rioja.", "## Body\nAged [1].", lesson)
    assert "WHY PEOPLE THINK SO: In many regions, prestige wines are linked with new oak." in text.splitlines()
    issues = [{"quote": "(In many regions, prestige wines are linked with new oak.)", "problem": "new_fact",
               "explanation": "no claim", "replacement": ""},
              {"quote": "MISCONCEPTION: Top Rioja means new barrels.", "problem": "new_fact", "explanation": "x",
               "replacement": "Long oak ageing means new barrels."}]
    _, _, out, rec = lessons.apply_check("Rioja.", "## Body\nAged [1].", lesson, issues, 1)
    assert out["misconceptions"][0]["why"] == ""
    assert out["misconceptions"][0]["belief"] == "Long oak ageing means new barrels."
    assert len(rec["fixed"]) == 2 and rec["unresolved"] == []


def test_a_misconception_carries_no_label_of_its_own():
    from intelligence.services import articles
    assert articles.unlabel("Often thought: long oak ageing means new barrels.") == "Long oak ageing means new barrels."
    assert articles.unlabel("In fact: white Gran Reserva exists [1].") == "White Gran Reserva exists [1]."
    assert articles.unlabel("Infact-free text stays.") == "Infact-free text stays."


def test_article_job_saves_the_checked_lesson(conn, ws, monkeypatch):
    from intelligence.jobs import wiki as wj
    from intelligence.jobs.context import JobContext

    tid = _lesson_topic(conn, ws, monkeypatch)
    seen = []

    async def fake(self, prompt, profile):
        seen.append(profile.name)
        if profile.name == "lesson_check":
            assert "Claims:\n[1]" in prompt and "BODY:\n## How" in prompt
            return _outcome(structured={"issues": [{"quote": "Offers needed [2].", "problem": "new_fact",
                                                    "explanation": "claim 2 says something else",
                                                    "replacement": ""}]})
        return _outcome(structured={**RAW, "disputes": ["A says x [1]; B says y [2]."]})

    monkeypatch.setattr(JobContext, "session", fake)
    assert _run(wj.topic_article, _ctx(conn, ws, "topic_article", {"topic_id": str(tid)}))[0] == "completed"
    assert seen == ["topic_article", "lesson_check"]
    art = wiki.get_topic(conn, tid)["article"]
    assert "Offers needed" not in art["body_md"] and "Noindex excludes [1]." in art["body_md"]
    assert art["lesson"]["check"]["status"] == "checked" and len(art["lesson"]["check"]["fixed"]) == 1
    assert art["lesson"]["disputes"] == ["A says x [1]; B says y [2]."]


# --------------------------------------------------------------------------- matching to existing claims

OTHER = [{"url": "https://schema.org/Product", "locator": "Properties", "relation": "supports"}]


def _verified_job(conn, ws, findings):
    """A run in 'verifying' with one staged finding per statement, each citing a second source."""
    job = repo.enqueue_job(conn, ws, "follow-up")
    repo.stage_bundle(conn, job, ws, {"task_id": "t2", "status": "completed", "findings": [
        {"statement": s, "evidence": OTHER, "verification_status": "pending"} for s in findings]})
    repo.update_job(conn, job, status="verifying")
    return job, [r["id"] for r in conn.execute("SELECT id FROM finding WHERE job_id = %s ORDER BY ordinal", (job,))]


def _verdicts(ids):
    return {"verdicts": [{"finding_id": str(i), "verdict": "supported", "note": "", "corrected_statement": "",
                          "source_types": [], "retraction_or_withdrawal_found": False} for i in ids]}


def _refs(prompt):
    import re
    return {s: r for r, s in re.findall(r"(K\d+) \(recorded [\d-]+\): (.+)", prompt)}


def test_repeats_and_updates_change_existing_claims_instead_of_adding(conn, ws, monkeypatch):
    from intelligence.jobs import research as rj
    from intelligence.jobs.context import JobContext
    from tests.test_services import claims_from_job

    _, old = claims_from_job(conn, ws)
    noindex, rich = old[0]["claim_id"], old[1]["claim_id"]
    said = [knowledge.current_version(conn, c)["statement"] for c in (noindex, rich)]
    tid = wiki.create_topic(conn, ws, "Rich results")
    wiki.assign_claim(conn, tid, rich)
    rich_v1 = knowledge.current_version(conn, rich)["id"]
    conn.execute("INSERT INTO topic_article (topic_id, version, lede, body_md, claim_version_ids) "
                 "VALUES (%s, 1, 'l', 'b', %s::uuid[])", (tid, [str(rich_v1)]))
    job, ids = _verified_job(conn, ws, [
        "A product page carrying a robots noindex directive is excluded from the search index.",
        "Since 2026, product rich results need offers plus either review or aggregateRating.",
        "Hreflang tags tell search engines which language version to show.",
    ])
    seen = []

    async def fake(self, prompt, profile):
        seen.append(profile.name)
        if profile.name == "verification":
            return _outcome(structured=_verdicts(ids))
        assert profile.name == "claim_match"
        assert "Hreflang" not in prompt  # no similar claim: new without asking
        refs = _refs(prompt)
        return _outcome(structured={"matches": [
            {"finding_id": str(ids[0]), "claim": refs[said[0]], "relation": "same", "reason": "same"},
            {"finding_id": str(ids[1]), "claim": refs[said[1]], "relation": "updates",
             "reason": "the requirement changed in 2026"}]})

    monkeypatch.setattr(JobContext, "session", fake)
    assert _run(rj.verification, _ctx(conn, ws, "verification", {"parent_job_id": str(job)}))[0] == "completed"
    assert seen == ["verification", "claim_match"]

    # Three published, but only one new claim: the repeat strengthened one, the update revised the other.
    assert len(wiki.current_claims(conn, ws)) == 3
    n = knowledge.current_version(conn, noindex)
    assert n["version"] == 1
    assert conn.execute("SELECT count(*) c FROM evidence_link WHERE claim_version_id = %s",
                        (n["id"],)).fetchone()["c"] == 2
    r = knowledge.current_version(conn, rich)
    assert r["version"] == 2 and r["statement"].startswith("Since 2026") and "2026" in r["change_note"]
    # Only the source checked against the new wording supports it; the old one stays as context.
    rel = {e["url"]: e["relation"] for e in conn.execute(
        "SELECT s.url, e.relation FROM evidence_link e JOIN source s ON s.id = e.source_id "
        "WHERE e.claim_version_id = %s", (r["id"],))}
    assert rel == {OTHER[0]["url"]: "supports", BUNDLE["findings"][1]["evidence"][0]["url"]: "context"}
    assert wiki.article_needs_update(conn, tid)  # the page that holds it will be rewritten
    f = [_finding(conn, i) for i in ids]
    assert all(x["review_status"] == "accepted" for x in f)
    assert f[0]["verification"]["match"]["relation"] == "same"
    assert f[2]["verification"]["match"] == {"relation": "new", "reason": "no similar claim"}
    assert "1 updated existing claims, 1 confirmed existing claims" in repo.get_job(conn, job)["status_reason"]


def test_a_failed_match_publishes_as_new_claims(conn, ws, monkeypatch):
    from types import SimpleNamespace as NS

    from intelligence.jobs import research as rj
    from intelligence.jobs.context import JobContext
    from tests.test_services import claims_from_job

    claims_from_job(conn, ws)
    job, ids = _verified_job(conn, ws, ["A product page carrying a robots noindex directive is excluded from the index."])

    async def fake(self, prompt, profile):
        if profile.name == "verification":
            return _outcome(structured=_verdicts(ids))
        o = _outcome()
        o.result = NS(**{**vars(o.result), "is_error": True, "subtype": "error_max_turns"})
        return o

    monkeypatch.setattr(JobContext, "session", fake)
    assert _run(rj.verification, _ctx(conn, ws, "verification", {"parent_job_id": str(job)}))[0] == "completed"
    assert len(wiki.current_claims(conn, ws)) == 3
    assert "match" not in _finding(conn, ids[0])["verification"]


def test_an_update_never_revives_a_withdrawn_claim(conn, ws):
    from tests.test_services import claims_from_job

    _, old = claims_from_job(conn, ws)
    knowledge.revise_claim(conn, old[1]["claim_id"], statement="", rationale="wrong", withdraw=True)
    job, ids = _verified_job(conn, ws, ["Product rich results need offers plus review or aggregateRating."])
    conn.execute("UPDATE finding SET verification = %s WHERE id = %s", (Jsonb({
        "verdict": "supported", "match": {"relation": "updates", "claim_id": str(old[1]["claim_id"])}}), ids[0]))
    out = knowledge.auto_publish(conn, job)
    assert (out["published"], out["revised"]) == (1, 0)
    assert knowledge.current_version(conn, old[1]["claim_id"])["status"] == "withdrawn"


def test_candidates_need_shared_words(conn, ws):
    from tests.test_services import claims_from_job

    claims_from_job(conn, ws)
    hits = knowledge.claim_candidates(conn, ws, "Do product rich results need offers?")
    assert [h["statement"] for h in hits] == ["Product rich results need offers, review or aggregateRating."]
    assert knowledge.claim_candidates(conn, ws, "Hreflang tags pick a language.") == []


SHARE = "https://example.org/grower-share"


def _challenged(conn, ws, statement="Grower share of shipments fell from 25% to 18%."):
    """A finding whose one source the researcher labelled 'challenges', although it backs the statement."""
    job = repo.enqueue_job(conn, ws, "deep dive")
    repo.stage_bundle(conn, job, ws, {"task_id": "t", "status": "completed", "findings": [
        {"statement": statement, "verification_status": "pending",
         "evidence": [{"url": SHARE, "locator": "table 2", "relation": "challenges"}]}]})
    fid = conn.execute("SELECT id FROM finding WHERE job_id = %s", (job,)).fetchone()["id"]
    return job, fid


def _verdict(fid, relation):
    return {"finding_id": str(fid), "verdict": "supported", "note": "table 2 gives both figures",
            "corrected_statement": "", "restated": "", "retraction_or_withdrawal_found": False,
            "source_types": [{"url": SHARE, "source_type": "industry_opinion", "title": "", "relation": relation}]}


def test_the_verifier_relabels_sources_and_a_claim_needs_one_that_backs_it(conn, ws):
    job, fid = _challenged(conn, ws)
    knowledge.save_verdict(conn, ws, job, _verdict(fid, "supports"))
    assert conn.execute("SELECT relation FROM finding_evidence WHERE finding_id = %s",
                        (fid,)).fetchone()["relation"] == "supports"
    assert knowledge.auto_publish(conn, job)["published"] == 1
    link = conn.execute("SELECT relation FROM evidence_link").fetchone()
    assert link["relation"] == "supports"

    job2, fid2 = _challenged(conn, ws, "Grower share of shipments is rising fast.")
    knowledge.save_verdict(conn, ws, job2, _verdict(fid2, "challenges"))
    out = knowledge.auto_publish(conn, job2)
    assert out["published"] == 0 and "no cited source that backs it" in out["held"][0]["reason"]


def test_relabel_job_fixes_claims_with_no_backing_source(conn, ws, monkeypatch):
    from intelligence.jobs import relabel
    from intelligence.jobs.context import JobContext

    job, fid = _challenged(conn, ws)
    conn.execute("UPDATE finding SET verification = %s WHERE id = %s",
                 (Jsonb({"verdict": "supported", "note": "table 2 gives both figures"}), fid))
    assert knowledge.auto_publish(conn, job)["published"] == 1  # an old verdict, without labels of its own
    [claim] = relabel.candidates(conn)
    assert claim["note"] == "table 2 gives both figures" and claim["evidence"][0]["relation"] == "challenges"
    assert relabel.enqueue_once(conn) and relabel.enqueue_once(conn) is None

    prompts = []

    async def fake(self, prompt, profile):
        prompts.append(prompt)
        return _outcome(structured={"claims": [{"ref": "c1", "sources": [
            {"url": SHARE + "/", "relation": "supports", "why": "gives both shares"}]}]})

    monkeypatch.setattr(JobContext, "session", fake)
    status, reason = _run(relabel.relabel, _ctx(conn, ws, "relabel"))
    assert status == "completed" and "relabelled 1 sources" in reason and "0 claims still" in reason
    assert "labelled challenges" in prompts[0] and "table 2 gives both figures" in prompts[0]
    assert {r["relation"] for r in conn.execute("SELECT relation FROM evidence_link")} == {"supports"}
    assert conn.execute("SELECT relation FROM finding_evidence WHERE finding_id = %s",
                        (fid,)).fetchone()["relation"] == "supports"
    assert relabel.candidates(conn) == []
    assert conn.execute("SELECT 1 FROM audit_event WHERE action = 'claim.relabelled'").fetchone()
