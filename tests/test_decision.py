"""The open decision on a skill: what changed, both reports, and the test as the owner sees it."""

import pytest
from psycopg.types.json import Jsonb

from intelligence.db import repo
from intelligence.seed import run_seed
from intelligence.services import decision, inbox, skills, trail

OLD = """# Audit
## Checks
- A price of 0 is **Blocking** [09c28210].
- Say which feature you chose and why.

## Output format
```
Target feature: <feature>
Verdict: <N problems>

| # | Area | Severity | Problem |
|---|------|----------|---------|
```
"""
NEW = """# Audit
## Checks
- A price of 0 is **Warning** [09c28210].
- Say which feature you chose, in a few words.
- A missing currency is **Blocking**.

## Output format
```
Verdict: <BLOCKING | NOT BLOCKING>
Target feature: <feature>

### Blocking
| # | Area | Problem |
|---|------|---------|

### Warning
| # | Area | Problem |
|---|------|---------|
```
"""
REPORT = """```
Target feature: merchant listing
Verdict: 1 problem
```

| # | Area | Severity | Problem |
|---|------|----------|---------|
| 1 | Price | Warning | It differs from the page |
| 2 | Canonical | Blocking | Points to a category |
"""
REPORT2 = """Verdict: BLOCKING, 1 problem
Target feature: merchant listing

### Blocking
| # | Area | Problem |
|---|---|---|
| 1 | Canonical | It points to a category |

### Warning
| # | Area | Problem |
|---|---|---|
| 2 | Price | It differs from the page |
"""
SPEC = {"name": "Audit", "description": "Audits a page.", "instructions": OLD, "capabilities": []}
CASES = [{"name": "must", "input": "a", "critical": True}, {"name": "may", "input": "b"}]


@pytest.fixture
def two(conn):
    """A skill with version 1 in use and version 2 proposed, decided by the owner (automatic skills off)."""
    run_seed(conn)
    ws = "ecommerce-seo"
    manual(conn, ws)
    r1 = skills.create_candidate(conn, ws, SPEC, cases=CASES)
    _test(conn, r1, {"must": (True, False), "may": (True, True)})
    skills.review_version(conn, r1["version_id"], decision="approve", rationale="ok")
    r2 = skills.create_candidate(conn, ws, {**SPEC, "instructions": NEW}, skill_id=r1["skill_id"],
                                 parent_version_id=r1["version_id"])
    return ws, r1, r2


def manual(conn, ws):
    """The owner decides each version: the decision page, its question and its inbox item."""
    conn.execute("""UPDATE workspace SET config = config || '{"auto_skills": false}' WHERE id = %s""", (ws,))


def _test(conn, r, passed, *, base=None, status="completed", job=None, outputs=(REPORT, REPORT2)):
    """A test run with (proposed, in use) per case; None leaves a case open."""
    h = conn.execute("SELECT content_hash FROM skill_version WHERE id = %s", (r["version_id"],)).fetchone()["content_hash"]
    ids = {c["name"]: c for c in conn.execute("SELECT c.* FROM eval_case c JOIN skill_case s ON s.case_id = c.id "
                                             "WHERE s.skill_id = %s", (r["skill_id"],))}
    per = [{"case": n, "case_id": str(ids[n]["id"]), "critical": ids[n]["critical"], "candidate": p and p[0],
            "baseline": p and p[1]} for n, p in passed.items()]
    summary = {"cases": len(per), "per_case": per, "independent_cases": 1,
               "critical_failures": [x["case"] for x in per if x["critical"] and x["candidate"] is False],
               "regressions": [{"case": x["case"], "critical": x["critical"]} for x in per if x["baseline"] and x["candidate"] is False],
               "variants": {"candidate": {"pass_rate": 1}, "baseline": {"pass_rate": .5}}}
    run = conn.execute(
        """INSERT INTO eval_run (workspace_id, job_id, subject_type, subject_id, skill_id, content_hash, variants, status,
               summary, created_at, finished_at)
           VALUES ('ecommerce-seo',%s,'skill_version',%s,%s,%s,%s,%s,%s, now() - interval '4 minutes', now()) RETURNING id""",
        (job, r["version_id"], r["skill_id"], h, Jsonb([
            {"key": "candidate", "skill_version_id": str(r["version_id"])},
            {"key": "baseline", "skill_version_id": str(base) if base else None}]), status,
         Jsonb(summary) if status == "completed" else None)).fetchone()["id"]
    for n, p in passed.items():
        for variant, ok, text in zip(("candidate", "baseline"), p or (), reversed(outputs)):
            conn.execute("INSERT INTO eval_result (run_id, variant, case_id, trial, output, passed, score, checks) "
                         "VALUES (%s,%s,%s,1,%s,%s,1,'[]')", (run, variant, ids[n]["id"], text, ok))
    return run


def _text(pieces):
    return " ".join(t for t, _ in pieces)


def test_changes_mark_rules_and_only_the_words_that_changed():
    by = {(_text(c["was"]) if c["was"] else None): c for c in decision.changes({"instructions": OLD}, {"instructions": NEW})}
    price = by["A price of 0 is Blocking."]  # no emphasis marks, no claim id
    assert price["rule"] and [t for t, ch in price["now"] if ch] == ["Warning."] and price["section"] == "Checks"
    assert not by["Say which feature you chose and why."]["rule"]  # wording only
    added = by[None]
    assert added["rule"] and _text(added["now"]) == "A missing currency is Blocking."
    assert len(by) == 3  # the template is shown by the reports, not line by line
    same = {"instructions": OLD}
    assert decision.changes(same, same) == []
    tools = decision.changes({**same, "permitted_tools": []}, {**same, "permitted_tools": ["WebFetch"]})
    assert tools[0]["section"] == "Tools it may use" and tools[0]["rule"]


def test_parse_and_arrange_a_report():
    parts = decision.parse(REPORT)
    assert [(p["kind"], p["label"], p["tag"]) for p in parts] == [
        ("line", "Target feature", ""), ("line", "Verdict", ""), ("row", "Price", "Warning"), ("row", "Canonical", "Blocking")]
    laid = decision.arrange(parts, decision.template(NEW))
    assert [(p["group"], p["label"]) for p in laid] == [
        ("", "Verdict"), ("", "Target feature"), ("Blocking", "Canonical"), ("Warning", "Price")]
    assert decision.pair(parts, laid) == [[0, 1], [1, 0], [2, 3], [3, 2]]
    assert decision.parse("") == [] and decision.template("Just do it.") == ""
    # nothing is lost when the new layout has no place for a part
    assert len(decision.arrange(parts, "Verdict: <x>\nOther: <y>")) == len(parts)


def test_decision_before_the_test(conn, two):
    ws, r1, r2 = two
    d = decision.get(conn, r2["skill_id"])
    assert d["waiting"] and d["test"]["state"] == "none" and d["reports"] is None  # version 1 has written no report yet
    assert [c["name"] for c in d["test"]["cases"]] == ["must", "may"]  # the ones it has to pass come first
    assert d["test"]["minutes"] == 4
    conn.execute("""INSERT INTO skill_execution (workspace_id, skill_id, skill_version_id, input, output, content_hash)
                    VALUES (%s,%s,%s,'<title>Tent</title>',%s,'x')""", (ws, r1["skill_id"], r1["version_id"], REPORT))
    r = decision.get(conn, r2["skill_id"])["reports"]
    assert not r["real"] and r["moved"] and r["new"][0]["label"] == "Verdict"
    assert decision.last_run(conn, r1["skill_id"])["title"] == "Tent"
    assert decision.last_run(conn, r1["skill_id"])["result"] == "1 problem"
    assert decision.proof(conn, r1["version_id"]) == {"cases": 2, "passed": 2, "before": 1, "against": None}
    assert decision.inbox_text(conn, r2["version_id"]) == ("Replace version 1 with version 2? Audit", "Not tested yet")


def test_decision_after_the_test(conn, two):
    _, r1, r2 = two
    _test(conn, r2, {"must": (True, True), "may": (False, True)}, base=r1["version_id"])
    d = decision.get(conn, r2["skill_id"])
    assert d["test"]["state"] == "done" and d["gate"]["ok"] and d["test"]["against_version"] == 1
    assert [(c["old"], c["new"]) for c in d["test"]["cases"]] == [(True, True), (True, False)]
    assert d["reports"]["real"] and d["reports"]["moved"] and len(d["reports"]["pairs"]) == 4
    assert decision.inbox_text(conn, r2["version_id"])[1] == "Passed the test: 1 of 2"
    skills.review_version(conn, r2["version_id"], decision="defer", rationale="later")
    assert not decision.get(conn, r2["skill_id"])["waiting"]  # it stays proposed, but asks for nothing
    skills.review_version(conn, r2["version_id"], decision="reject", rationale="no")
    assert decision.get(conn, r2["skill_id"]) is None


def test_failed_test_and_a_test_against_another_version(conn, two):
    _, r1, r2 = two
    _test(conn, r2, {"must": (False, True), "may": (True, True)}, base=None)
    d = decision.get(conn, r2["skill_id"])
    assert not d["gate"]["ok"] and d["test"]["against_version"] is None
    assert d["reports"] is None  # those reports compare it with no skill, not with version 1
    assert decision.inbox_text(conn, r2["version_id"])[1] == "Did not pass the test: 1 of 2"


def test_running_test_counts_finished_cases(conn, two):
    ws, r1, r2 = two
    jid = repo.enqueue_job(conn, ws, "t", kind="evaluation", input={
        "subject_type": "skill_version", "subject_id": str(r2["version_id"]), "skill_id": str(r2["skill_id"])})
    assert decision.get(conn, r2["skill_id"])["test"]["state"] == "queued"
    assert decision.progress(conn, jid, str(r2["skill_id"])) == {"done": 0, "total": 2}
    conn.execute("UPDATE research_job SET status = 'running', started_at = now() WHERE id = %s", (jid,))
    _test(conn, r2, {"must": (True, False), "may": None}, base=r1["version_id"], status="running", job=jid)
    t = decision.get(conn, r2["skill_id"])["test"]
    assert t["state"] == "running" and [(c["old"], c["new"]) for c in t["cases"]] == [(False, True), (None, None)]
    live = next(j for j in trail.running(conn) if j["id"] == jid)
    assert live["progress"] == {"done": 1, "total": 2, "doing": "Testing"}
    assert decision.inbox_text(conn, r2["version_id"])[1] == "The test is running"
    conn.execute("UPDATE research_job SET status = 'failed', status_reason = 'no luck' WHERE id = %s", (jid,))
    conn.execute("UPDATE eval_run SET status = 'failed' WHERE job_id = %s", (jid,))
    t = decision.get(conn, r2["skill_id"])["test"]
    assert t["state"] == "none" and t["error"] == "no luck" and t["cases"][0]["new"] is None


def test_first_version_and_no_proposal(conn):
    run_seed(conn)
    manual(conn, "ecommerce-seo")
    r = skills.create_candidate(conn, "ecommerce-seo", SPEC)
    d = decision.get(conn, r["skill_id"])
    assert d["base"] is None and d["changes"] == [] and d["reports"] is None and d["waiting"]
    assert decision.inbox_text(conn, r["version_id"])[0] == "Start using this skill? Audit"
    assert len([i for i in inbox.list_open(conn) if i["object_id"] == r["version_id"]]) == 1
