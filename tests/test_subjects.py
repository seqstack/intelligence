"""One encyclopedia: research is filed in one place, and older installs' separate subjects are folded into it."""

import anyio

from intelligence.db import repo
from intelligence.jobs import ask as ask_mod
from intelligence.jobs.context import JobContext
from intelligence.services import knowledge, subjects, wiki
from tests.test_autopublish import _job_with_findings
from tests.test_services import _outcome, claims_from_job, ws  # noqa: F401  (fixture)
from tests.test_story import client  # noqa: F401  (fixture)

count = lambda conn, t: conn.execute(f"SELECT count(*) n FROM {t}").fetchone()["n"]  # noqa: E731


def _published(conn, ws, texts):
    job, ids = _job_with_findings(conn, ws, [(t, {"verdict": "supported"}, True) for t in texts])
    knowledge.auto_publish(conn, job)
    repo.update_job(conn, job, status="published")
    claims = [conn.execute("SELECT claim_id FROM claim_version v JOIN finding f ON f.claim_version_id = v.id WHERE f.id = %s",
                           (i,)).fetchone()["claim_id"] for i in ids]
    return job, ids, claims


def _sources(conn, claim):
    return conn.execute("SELECT s.* FROM evidence_link e JOIN source s ON s.id = e.source_id JOIN claim_version v "
                        "ON v.id = e.claim_version_id WHERE v.claim_id = %s", (claim,)).fetchall()


def test_subjects_fold_into_one_encyclopedia(client, conn):
    seo, wine = "ecommerce-seo", "wine-sensory-analysis"
    _, _, (a,) = _published(conn, seo, ["Canonical tags consolidate duplicate pages."])
    _, _, (b,) = _published(conn, wine, ["Lees ageing adds texture to the mid-palate."])  # cites the same source
    assert _sources(conn, a)[0]["id"] != _sources(conn, b)[0]["id"]
    page = wiki.create_topic(conn, wine, "Lees ageing")
    wiki.assign_claim(conn, page, b)
    conn.execute("UPDATE workspace SET config = config || '{\"auto_publish\": false, \"wiki_exclusions\": [\"x:y\"]}' "
                 "WHERE id = %s", (wine,))
    before = {t: count(conn, t) for t in ("claim", "finding", "research_job", "topic", "skill", "seed_context")}
    skills_before = {r["slug"] for r in conn.execute("SELECT slug FROM skill")}

    out = subjects.unify(conn)
    assert set(out["merged"]) == {seo, wine, "rnaseq-experimental-design"} and out["sources_merged"] == 1
    w = conn.execute("SELECT * FROM workspace").fetchall()
    assert [x["id"] for x in w] == ["main"] and w[0]["name"] == "Encyclopedia"
    # Nothing is lost: every row is still there, now in the one encyclopedia.
    assert {t: count(conn, t) for t in before} == before
    assert {r["slug"] for r in conn.execute("SELECT slug FROM skill")} == skills_before
    assert len({r["seed_key"] for r in conn.execute("SELECT seed_key FROM seed_context")}) == before["seed_context"]
    for t in ("claim", "finding", "research_job", "topic", "source", "skill", "inbox_item"):
        assert count(conn, f"{t} WHERE workspace_id <> 'main'") == 0, t
    # The source both cited is kept once, and both claims cite it.
    assert _sources(conn, a)[0]["id"] == _sources(conn, b)[0]["id"] and count(conn, "source") == 1
    # The research rules of each subject are kept; a switch the owner turned off stays off.
    cfg = w[0]["config"]
    assert "For E-commerce SEO: Prefer Google Search Central" in cfg["source_policy"]
    assert "For Wine & Sensory Analysis:" in cfg["source_policy"] and cfg["auto_publish"] is False
    assert cfg["wiki_exclusions"] == ["x:y"] and "tasting-analysis" in cfg["capabilities"]
    assert subjects.unify(conn) is None  # once only

    # Research is filed in the encyclopedia; no subject is ever made for it.
    r = client.post("/api/research", json={"prompt": "Where does quantum end?", "mode": "quick"}).json()
    job = repo.get_job(conn, r["id"])
    assert r["workspace_id"] == job["workspace_id"] == "main" and job["mode"] == "quick"
    assert client.post("/api/research", json={"prompt": "Where does quantum end?", "mode": "nope"}).status_code == 422
    assert count(conn, "workspace") == 1
    assert client.post("/api/workspaces", json={"name": "Physics"}).status_code == 405


def test_a_fresh_install_gets_its_encyclopedia(conn):
    assert subjects.unify(conn) is None
    assert subjects.main(conn)["id"] == "main" and subjects.main(conn)["name"] == "Encyclopedia"
    assert subjects.start(conn, "What is a lees?", "auto")["workspace_id"] == "main"
    assert count(conn, "workspace") == 1


def test_a_conversation_that_matches_nothing_has_no_subject(client, conn, monkeypatch):
    a = anyio.run(ask_mod.answer, conn, "tannin structure of old vines")
    assert a["workspace_id"] is None and a["workspace_name"] is None
    assert all(j["id"] != str(a["job_id"]) for j in client.get("/api/workspaces/ecommerce-seo/jobs").json())
    assert next(j for j in client.get("/api/jobs").json() if j["id"] == str(a["job_id"]))["workspace_id"] is None
    claims_from_job(conn, "ecommerce-seo")

    async def fake(self, prompt, profile):
        return _outcome(structured={"answerable": "no", "answer_md": "Not covered.", "cited": [], "research_prompt": "q"})

    monkeypatch.setattr(JobContext, "session", fake)
    a = anyio.run(ask_mod.answer, conn, "Does a product page obey quantum mechanics?")
    assert a["claims_considered"] and a["workspace_id"] is None  # similar words are not the same subject
