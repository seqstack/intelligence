"""Database tests against the intelligence_test database (rebuilt per test)."""

import os

import psycopg
import pytest
from claude_agent_sdk.types import RateLimitInfo

from intelligence import db
from intelligence.db import repo
from intelligence.runtime.events import RuntimeEvent
from intelligence.runtime.ratelimit import Decision, RateLimitMonitor
from intelligence.seed import load, run_seed

TEST_DSN = os.environ.get("INTELLIGENCE_TEST_DSN", "postgresql:///intelligence_test")

BUNDLE = {
    "task_id": "t1",
    "status": "completed",
    "findings": [
        {"statement": "Product snippets require name plus review, aggregateRating or offers.",
         "evidence": [{"url": "https://developers.google.com/search/docs/product?utm_source=x#req",
                       "locator": "Required properties", "relation": "supports"}],
         "verification_status": "pending", "confidence": "high"},
        {"statement": "Structured data is not a general ranking factor.",
         "evidence": [{"url": "https://developers.google.com/search/docs/product/",
                       "locator": "Overview", "relation": "supports"}],
         "verification_status": "pending"},
    ],
}


@pytest.fixture
def conn():
    c = db.connect(TEST_DSN)
    assert c.info.dbname.endswith("_test"), "refusing to reset a non-test database"
    c.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
    db.migrate(c)
    yield c
    c.close()


def test_migrate_is_idempotent(conn):
    assert db.migrate(conn) == []
    assert conn.execute("SELECT extversion FROM pg_extension WHERE extname='vector'").fetchone()


def test_seed_idempotent_and_preserves_user_changes(conn):
    first = run_seed(conn)
    assert all(r["created"] for r in first) and len(first) == 3
    conn.execute("UPDATE workspace SET name = 'My SEO' WHERE id = 'ecommerce-seo'")
    second = run_seed(conn)
    assert not any(r["created"] for r in second) and not any(r["contexts_added"] for r in second)
    assert repo.get_workspace(conn, "ecommerce-seo")["name"] == "My SEO"
    consents = {r["consent"] for r in conn.execute("SELECT consent FROM seed_context")}
    assert consents == {"pending"}
    assert conn.execute("SELECT count(*) n FROM research_job").fetchone()["n"] == 0  # no auto-run
    prompts = [w["config"]["initial_prompt"] for w in load()["workspaces"]]
    assert all(len(p) > 200 for p in prompts)


def test_queue_claims_each_job_once(conn):
    run_seed(conn)
    j1 = repo.enqueue_job(conn, "ecommerce-seo", "q1")
    j2 = repo.enqueue_job(conn, "ecommerce-seo", "q2")
    other = db.connect(TEST_DSN)
    with conn.transaction(), other.transaction():
        a = repo.claim_next_job(conn, "w1")
        b = repo.claim_next_job(other, "w2")  # first row is locked -> skipped, not waited on
    assert {a["id"], b["id"]} == {j1, j2}
    assert repo.claim_next_job(conn, "w3") is None
    assert a["status"] == "running" and a["attempts"] == 1
    other.close()


def test_cancel_and_stale_recovery(conn):
    run_seed(conn)
    j = repo.enqueue_job(conn, "ecommerce-seo", "q")
    assert repo.request_cancel(conn, j) == "cancelled"  # queued -> cancelled directly
    j2 = repo.enqueue_job(conn, "ecommerce-seo", "q2")
    repo.claim_next_job(conn, "w1")
    assert repo.request_cancel(conn, j2) == "cancel_requested"
    assert repo.heartbeat(conn, j2) == "cancel_requested"
    conn.execute("UPDATE research_job SET heartbeat_at = now() - interval '1 hour' WHERE id=%s", (j2,))
    assert repo.recover_stale_jobs(conn, stale_after_s=60) == 1


def test_stage_bundle_idempotent_with_source_dedup(conn):
    run_seed(conn)
    j = repo.enqueue_job(conn, "ecommerce-seo", "q")
    r1 = repo.stage_bundle(conn, j, "ecommerce-seo", BUNDLE)
    r2 = repo.stage_bundle(conn, j, "ecommerce-seo", BUNDLE)
    assert not r1["duplicate"] and r1["findings"] == 2 and r2["duplicate"]
    assert conn.execute("SELECT count(*) n FROM finding").fetchone()["n"] == 2
    # utm param, fragment and trailing slash normalised away -> one source
    srcs = conn.execute("SELECT canonical_url FROM source").fetchall()
    assert [s["canonical_url"] for s in srcs] == ["https://developers.google.com/search/docs/product"]


def test_sources_and_findings_are_workspace_scoped(conn):
    run_seed(conn)
    j1 = repo.enqueue_job(conn, "ecommerce-seo", "q")
    j2 = repo.enqueue_job(conn, "wine-sensory-analysis", "q")
    repo.stage_bundle(conn, j1, "ecommerce-seo", BUNDLE)
    repo.stage_bundle(conn, j2, "wine-sensory-analysis", BUNDLE)
    rows = conn.execute("SELECT workspace_id, count(*) n FROM source GROUP BY 1 ORDER BY 1").fetchall()
    assert [(r["workspace_id"], r["n"]) for r in rows] == [("ecommerce-seo", 1), ("wine-sensory-analysis", 1)]


def test_search_claims_only_current_reviewed_in_workspace(conn):
    run_seed(conn)
    for ws, status in (("ecommerce-seo", "reviewed"), ("wine-sensory-analysis", "reviewed"),
                       ("ecommerce-seo", "withdrawn")):
        cid = conn.execute("INSERT INTO claim (workspace_id) VALUES (%s) RETURNING id", (ws,)).fetchone()["id"]
        conn.execute("INSERT INTO claim_version (claim_id, version, statement, status) VALUES (%s,1,%s,%s)",
                     (cid, f"structured data merchant listings {status}", status))
    hits = repo.search_claims(conn, "ecommerce-seo", "merchant listings")
    assert [h["status"] for h in hits] == ["reviewed"]


def test_rate_limit_store_roundtrip_and_gating(conn):
    store = repo.PgRateLimitStore(conn)
    m = RateLimitMonitor(store)
    future = 4_102_444_800  # 2100-01-01
    d, _ = m.observe(RateLimitInfo(status="rejected", rate_limit_type="five_hour", resets_at=future))
    assert d is Decision.HALT
    fresh = RateLimitMonitor(repo.PgRateLimitStore(conn))  # another worker
    assert fresh.preflight(multi_agent=False)[0] is False
    assert fresh.blocked_until() == future


def test_event_insert_is_idempotent(conn):
    run_seed(conn)
    j = repo.enqueue_job(conn, "ecommerce-seo", "q")
    ev = RuntimeEvent("job.started", "job-x", 1, 1_796_000_000.0, "main", {"model": "m"})
    repo.insert_event(conn, j, ev)
    repo.insert_event(conn, j, ev)
    assert conn.execute("SELECT count(*) n FROM job_event").fetchone()["n"] == 1


def test_canonical_url():
    assert repo.canonical_url("HTTPS://Example.com/a/?utm_medium=x&b=1#frag") == "https://example.com/a?b=1"


def test_wrong_database_guard():
    c = db.connect("postgresql:///intelligence")
    assert not c.info.dbname.endswith("_test")
    c.close()
    with pytest.raises(psycopg.errors.CheckViolation):
        tc = db.connect(TEST_DSN)
        tc.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
        db.migrate(tc)
        tc.execute("INSERT INTO workspace (id, name, kind) VALUES ('x', 'x', 'invalid-kind')")
