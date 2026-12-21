"""API v1: the owner's own apps find skills, read them with their facts as they stand now, and run them."""

import pytest
from fastapi.testclient import TestClient

from intelligence.services import skills
from tests.conftest import TEST_DSN
from tests.test_library import make_claims
from tests.test_library import ws  # noqa: F401  (fixture)
from tests.test_services import SPEC


@pytest.fixture
def client(conn, monkeypatch):
    monkeypatch.setenv("INTELLIGENCE_DSN", TEST_DSN)
    from intelligence.api import app

    with TestClient(app) as c:
        yield c


def _live(conn, ws, claims):
    r = skills.create_candidate(conn, ws, SPEC, claim_version_ids=[str(c["claim_version_id"]) for c in claims])
    skills.use_anyway(conn, r["version_id"], "set up for the test")
    return r


def test_an_app_finds_a_skill_and_reads_it_with_its_facts_as_they_stand_now(conn, ws, client):
    cl = make_claims(conn, ws, 2)
    r = _live(conn, ws, cl)
    slug = conn.execute("SELECT slug FROM skill WHERE id = %s", (r["skill_id"],)).fetchone()["slug"]
    assert "endpoints" in client.get("/api/v1").json()

    found = client.get("/api/v1/skills", params={"q": SPEC["name"].split()[0]}).json()["skills"]
    assert [s["slug"] for s in found] == [slug]
    assert found[0]["links"]["run"].endswith(f"/api/v1/skills/{slug}/run")

    s = client.get(f"/api/v1/skills/{slug}").json()
    assert s["version"] == 1 and s["steps"] == SPEC["instructions"] and s["warnings"] == []
    assert SPEC["instructions"].strip() in s["system_prompt"]
    assert {f["id"] for f in s["facts"]} == {str(c["claim_id"]) for c in cl}
    assert client.get(f"/api/v1/skills/{r['skill_id']}").json()["slug"] == slug  # by id too

    # A fact changes in the encyclopedia: the app sees the new wording, and that it changed, without a new version.
    old = conn.execute("SELECT * FROM claim_version WHERE id = %s", (cl[0]["claim_version_id"],)).fetchone()
    conn.execute("""INSERT INTO claim_version (claim_id, version, statement, scope, limitations, confidence, status)
                    SELECT claim_id, version + 1, 'A newer reading of the same fact.', scope, limitations, 'high',
                           'reviewed' FROM claim_version WHERE id = %s""", (old["id"],))
    facts = client.get(f"/api/v1/skills/{slug}/facts").json()
    changed = next(f for f in facts["facts"] if f["id"] == str(old["claim_id"]))
    assert changed["statement"] == "A newer reading of the same fact." and changed["changed_since_written"]
    assert changed["said_when_written"] == old["statement"] and len(facts["warnings"]) == 1
    md = client.get(f"/api/v1/skills/{slug}/SKILL.md").text
    assert md.startswith("---\nname: ") and "## Facts it rests on" in md and "A newer reading" in md


def test_only_skills_in_use_are_served(conn, ws, client):
    cl = make_claims(conn, ws, 1)
    proposed = skills.create_candidate(conn, ws, {**SPEC, "name": "Proposed only"},
                                       claim_version_ids=[str(cl[0]["claim_version_id"])])
    assert client.get(f"/api/v1/skills/{proposed['skill_id']}").status_code == 404
    assert client.get("/api/v1/skills").json()["skills"] == []
    r = _live(conn, ws, cl)
    conn.execute("UPDATE skill SET retired_at = now() WHERE id = %s", (r["skill_id"],))
    assert client.get(f"/api/v1/skills/{r['skill_id']}").status_code == 404


def test_an_app_runs_a_skill_and_polls_for_the_result(conn, ws, client):
    r = _live(conn, ws, make_claims(conn, ws, 1))
    run = client.post(f"/api/v1/skills/{r['skill_id']}/run", json={"input": "Audit https://example.com/p/1",
                                                                     "app": "shop-checker"})
    assert run.status_code == 202 and run.json()["status"] == "queued" and not run.json()["done"]
    job = conn.execute("SELECT * FROM research_job WHERE id = %s", (run.json()["id"],)).fetchone()
    assert job["kind"] == "skill_apply" and job["input"]["caller"] == "shop-checker"
    assert job["input"]["skill_id"] == str(r["skill_id"]) and "shop-checker" in job["title"]
    conn.execute("""UPDATE research_job SET status = 'completed', finished_at = now(),
                    output = '{"output": "Two problems.", "skill_version": 1, "stale_claims": 0}' WHERE id = %s""",
                 (job["id"],))
    done = client.get(f"/api/v1/runs/{job['id']}").json()
    assert done["done"] and done["output"] == "Two problems." and done["version"] == 1 and done["error"] is None
    assert client.get("/api/v1/runs/00000000-0000-0000-0000-000000000000").status_code == 404
    assert client.post(f"/api/v1/skills/{r['skill_id']}/run", content="input=x",
                       headers={"content-type": "text/plain"}).status_code == 422


def test_an_app_that_calls_claude_itself_reports_the_use_and_how_it_went(conn, ws, client):
    from intelligence.services import library

    cl = make_claims(conn, ws, 1)
    r = _live(conn, ws, cl)
    slug = conn.execute("SELECT slug FROM skill WHERE id = %s", (r["skill_id"],)).fetchone()["slug"]
    assert client.get(f"/api/v1/skills/{slug}").json()["links"]["used"].endswith(f"/api/v1/skills/{slug}/used")

    u = client.post(f"/api/v1/skills/{slug}/used", json={"app": "lab-notebook", "version": 1,
                                                          "input": "Plan 3 vs 3 mice", "output": "A plan"})
    assert u.status_code == 201
    u = u.json()
    assert u["skill"] == slug and u["version"] == 1 and u["app"] == "lab-notebook" and u["outcome"] is None
    row = next(x for x in library.library(conn, ws) if str(x["id"]) == str(r["skill_id"]))
    assert row["runs"] == 1 and row["last_used_at"] is not None  # counts as use: it won't fade

    # How it went, said later; said again, the latest word replaces the app's own earlier one.
    assert client.post(f"/api/v1/uses/{u['id']}", json={"outcome": "dropped"}).json()["outcome"] == "dropped"
    assert client.post(f"/api/v1/uses/{u['id']}", json={"outcome": "kept", "note": "used as is"}).json()["outcome"] == "kept"
    row = next(x for x in library.library(conn, ws) if str(x["id"]) == str(r["skill_id"]))
    assert (row["kept"], row["dropped"]) == (1, 0)

    # Nothing said: the use is still recorded, named after the app.
    bare = client.post(f"/api/v1/skills/{slug}/used", json={}).json()
    assert conn.execute("SELECT input FROM skill_execution WHERE id = %s", (bare["id"],)).fetchone()["input"] == "Used by an app"
    assert client.post(f"/api/v1/skills/{slug}/used", json={"version": 9}).status_code == 422
    assert client.post(f"/api/v1/skills/{slug}/used", json={"outcome": "great"}).status_code == 422
    assert client.post("/api/v1/skills/no-such-skill/used", json={}).status_code == 404
