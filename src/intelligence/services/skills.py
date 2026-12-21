"""Skill Factory (design §5): candidates, publication gate, rollback, retirement, export.

Rules enforced here:
* A candidate is never active until approved (active = skill.active_version_id).
* Approval requires a completed evaluation of the exact content hash with no
  critical regression or critical failure. This cannot be overridden.
* With automatic skills on (the default, workspace config ``auto_skills``), the finished test
  decides instead of the owner (``auto_decide``, decided_by 'gate'): no approval step, but no
  version is used without passing the same gate.
* Every decision (adopt, reject, defer, no change, rollback) writes a change decision
  linking the evidence available at decision time.
* Rollback moves the active pointer; history is never rewritten.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from intelligence.db import repo
from intelligence.db.repo import audit
from intelligence.services import GateError, inbox
from intelligence.services.knowledge import _review

CONTENT_FIELDS = ("description", "instructions", "applicability", "exclusions", "inputs", "outputs",
                  "permitted_tools")
ALLOWED_SKILL_TOOLS = {"WebSearch", "WebFetch"}  # read-only; skills never get shell or file writes
GATE = "gate"  # decided_by when the test decides


def auto_enabled(conn: psycopg.Connection, ws: str) -> bool:
    """Skills are written, tested and adopted without approval steps unless the owner turns it off."""
    row = conn.execute("SELECT config FROM workspace WHERE id = %s", (ws,)).fetchone()
    return bool(row) and (row["config"] or {}).get("auto_skills", True) is not False


def slugify(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:60] or "skill"


def content_hash(v: dict[str, Any]) -> str:
    payload = {k: v.get(k) for k in CONTENT_FIELDS}
    payload["permitted_tools"] = sorted(payload.get("permitted_tools") or [])
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:24]


def similar_skills(conn: psycopg.Connection, workspace_id: str, text: str, limit: int = 5) -> list[dict]:
    return conn.execute(
        """SELECT s.id, s.slug, s.name, sv.description, sv.version
           FROM skill s JOIN skill_version sv ON sv.id = coalesce(s.active_version_id,
               (SELECT id FROM skill_version WHERE skill_id = s.id ORDER BY version DESC LIMIT 1))
           WHERE s.workspace_id = %s
           ORDER BY word_similarity(%s, s.name || ' ' || sv.description) DESC LIMIT %s""",
        (workspace_id, text, limit),
    ).fetchall()


def create_candidate(conn: psycopg.Connection, workspace_id: str, spec: dict[str, Any], *,
                     skill_id: UUID | None = None, parent_version_id: UUID | None = None,
                     author_job_id: UUID | None = None, claim_version_ids: list[str] | None = None,
                     principle_version_ids: list[str] | None = None, motivated_by: dict | None = None,
                     cases: list[dict] | None = None, case_source: str = "author",
                     actor: str = "system", origin: str = "owner",
                     topic_id: UUID | str | None = None) -> dict[str, Any]:
    tools = [t for t in spec.get("permitted_tools") or [] if t in ALLOWED_SKILL_TOOLS]
    fields = {k: spec.get(k) or "" for k in CONTENT_FIELDS if k != "permitted_tools"}
    fields["permitted_tools"] = tools
    if not fields["instructions"].strip() or not fields["description"].strip():
        raise GateError("a skill needs a description and instructions")
    h = content_hash(fields)
    with conn.transaction():
        if skill_id is None:
            slug = base = slugify(spec.get("slug") or spec["name"])
            n = 2
            while conn.execute("SELECT 1 FROM skill WHERE workspace_id = %s AND slug = %s",
                               (workspace_id, slug)).fetchone():
                slug, n = f"{base}-{n}", n + 1
            skill_id = conn.execute(
                "INSERT INTO skill (workspace_id, slug, name, capabilities, origin) VALUES (%s,%s,%s,%s,%s) "
                "RETURNING id", (workspace_id, slug, spec["name"], spec.get("capabilities") or [], origin),
            ).fetchone()["id"]
            created = True
        else:
            created = False
            if spec.get("capabilities"):
                conn.execute("UPDATE skill SET capabilities = (SELECT array_agg(DISTINCT c) FROM unnest("
                             "capabilities || %s::text[]) c) WHERE id = %s", (spec["capabilities"], skill_id))
        dup = conn.execute("SELECT id, version FROM skill_version WHERE skill_id = %s AND content_hash = %s",
                           (skill_id, h)).fetchone()
        if dup:
            raise GateError(f"identical content already exists as version {dup['version']}")
        version = conn.execute("SELECT coalesce(max(version), 0) + 1 AS v FROM skill_version WHERE skill_id = %s",
                               (skill_id,)).fetchone()["v"]
        vid = conn.execute(
            """INSERT INTO skill_version (skill_id, version, description, instructions, applicability, exclusions,
                   inputs, outputs, permitted_tools, content_hash, parent_version_id, author_job_id, motivated_by)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
            (skill_id, version, fields["description"], fields["instructions"], fields["applicability"],
             fields["exclusions"], fields["inputs"], fields["outputs"], tools, h, parent_version_id,
             author_job_id, Jsonb(motivated_by or {})),
        ).fetchone()["id"]
        valid_claims = conn.execute(
            """SELECT cv.id FROM claim_version cv JOIN claim c ON c.id = cv.claim_id
               WHERE cv.id = ANY(%s::uuid[]) AND c.workspace_id = %s AND cv.status IN ('provisional','reviewed')""",
            ([str(x) for x in claim_version_ids or []], workspace_id),
        ).fetchall()
        for c in valid_claims:
            conn.execute("INSERT INTO skill_dependency (skill_version_id, claim_version_id) VALUES (%s,%s)",
                         (vid, c["id"]))
        for p in principle_version_ids or []:
            conn.execute("INSERT INTO skill_dependency (skill_version_id, principle_version_id) VALUES (%s,%s)",
                         (vid, p))
        if topic_id:
            conn.execute("INSERT INTO skill_topic (skill_id, topic_id) VALUES (%s,%s) ON CONFLICT DO NOTHING",
                         (skill_id, topic_id))
        attach_library_cases(conn, skill_id)
        for c in cases or []:
            add_case(conn, workspace_id, skill_id, c, source=case_source, source_ref=str(vid))
        if created:
            conn.execute(
                """INSERT INTO change_decision (workspace_id, object_type, object_id, to_version_id, decision,
                       summary, rationale, evidence, decided_by)
                   VALUES (%s,'skill',%s,%s,'created',%s,%s,%s,%s)""",
                (workspace_id, skill_id, vid, f"Candidate {spec['name']} v{version} proposed",
                 spec.get("rationale", ""), Jsonb({"claims": [str(c["id"]) for c in valid_claims],
                                                   **(motivated_by or {})}), actor),
            )
        audit(conn, actor, "skill.candidate_created", "skill_version", vid, skill_id=str(skill_id),
              version=version, content_hash=h)
    if not auto_enabled(conn, workspace_id):  # otherwise its test decides; nothing waits for the owner
        inbox.add(conn, workspace_id, "skill_candidate", "skill_version", vid,
                  f"Skill candidate: {spec.get('name') or ''} v{version}", skill_id=skill_id)
    return {"skill_id": skill_id, "version_id": vid, "version": version, "content_hash": h}


def queue_test(conn: psycopg.Connection, version_id: UUID, *, actor: str = "system",
               parent: UUID | None = None) -> UUID:
    """Queue the evaluation of a version, unless one is already waiting or running."""
    v = conn.execute("""SELECT sv.id, sv.version, sv.skill_id, s.name, s.workspace_id FROM skill_version sv
                        JOIN skill s ON s.id = sv.skill_id WHERE sv.id = %s""", (version_id,)).fetchone()
    if v is None:
        raise GateError("version not found")
    live = conn.execute(
        """SELECT id FROM research_job WHERE kind = 'evaluation' AND input->>'subject_id' = %s
           AND status IN ('queued','running','paused','cancel_requested') LIMIT 1""", (str(version_id),)).fetchone()
    if live:
        return live["id"]
    return repo.enqueue_job(conn, v["workspace_id"], f"Test {v['name']} v{v['version']}", kind="evaluation",
                            title=f"Test {v['name']} v{v['version']}"[:200], parent_job_id=parent, actor=actor,
                            input={"subject_type": "skill_version", "subject_id": str(version_id),
                                   "skill_id": str(v["skill_id"]), "trials": 1, "with_memory": False})


def attach_library_cases(conn: psycopg.Connection, skill_id: UUID) -> int:
    return conn.execute(
        """INSERT INTO skill_case (skill_id, case_id)
           SELECT s.id, c.id FROM skill s JOIN eval_case c ON c.workspace_id = s.workspace_id
           WHERE s.id = %s AND c.capability = ANY(s.capabilities)
           ON CONFLICT DO NOTHING""",
        (skill_id,),
    ).rowcount


def add_case(conn: psycopg.Connection, workspace_id: str, skill_id: UUID | None, c: dict[str, Any], *,
             source: str, source_ref: str | None = None) -> UUID:
    name = c["name"][:120]
    existing = conn.execute("SELECT id FROM eval_case WHERE workspace_id = %s AND name = %s",
                            (workspace_id, name)).fetchone()
    if existing:
        name = f"{name} ({source} {str(source_ref or '')[:6]})"
    checks = {"must_include": c.get("must_include") or [], "must_not_include": c.get("must_not_include") or [],
              "rubric": c.get("rubric") or []}
    cid = conn.execute(
        """INSERT INTO eval_case (workspace_id, capability, name, kind, input, checks, pass_threshold, critical,
               synthetic, source, source_ref)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
           ON CONFLICT (workspace_id, name) DO UPDATE SET input = eval_case.input RETURNING id""",
        (workspace_id, c.get("capability"), name, c.get("kind", "representative"), c["input"], Jsonb(checks),
         c.get("pass_threshold", 0.8), bool(c.get("critical")), c.get("synthetic", True), source, source_ref),
    ).fetchone()["id"]
    if skill_id:
        conn.execute("INSERT INTO skill_case (skill_id, case_id) VALUES (%s,%s) ON CONFLICT DO NOTHING",
                     (skill_id, cid))
    return cid


# --------------------------------------------------------------------------- evaluation gate

def latest_eval(conn: psycopg.Connection, version_id: UUID) -> dict[str, Any] | None:
    return conn.execute(
        """SELECT * FROM eval_run WHERE subject_type = 'skill_version' AND subject_id = %s
           AND status = 'completed' ORDER BY created_at DESC LIMIT 1""", (version_id,)).fetchone()


def publication_gate(conn: psycopg.Connection, version_id: UUID) -> dict[str, Any]:
    v = conn.execute("SELECT * FROM skill_version WHERE id = %s", (version_id,)).fetchone()
    if v is None:
        raise GateError("version not found")
    reasons: list[str] = []
    warnings: list[str] = []
    run = latest_eval(conn, version_id)
    if run is None:
        reasons.append("no completed evaluation for this version")
    elif run["content_hash"] != v["content_hash"]:
        reasons.append("the latest evaluation was for different content (candidate changed since)")
    else:
        s = run["summary"] or {}
        if s.get("cases", 0) == 0:
            reasons.append("evaluation ran no cases")
        for c in s.get("critical_failures", []):
            reasons.append(f"critical case failed: {c}")
        for c in s.get("regressions", []):
            (reasons if c.get("critical") else warnings).append(
                f"{'critical ' if c.get('critical') else ''}regression vs baseline: {c['case']}")
        cand = (s.get("variants") or {}).get("candidate", {})
        base = (s.get("variants") or {}).get("baseline")
        if base and cand.get("pass_rate", 0) < base.get("pass_rate", 0):
            warnings.append(f"pass rate {cand.get('pass_rate')} below baseline {base.get('pass_rate')}")
        if not s.get("independent_cases"):
            warnings.append("no independently authored test cases were evaluated")
    return {"ok": not reasons, "reasons": reasons, "warnings": warnings,
            "eval_run_id": run["id"] if run else None}


def review_version(conn: psycopg.Connection, version_id: UUID, *, decision: str, rationale: str,
                   reviewer: str = "owner", scope: str | None = None, alternatives: str = "",
                   limitations: str = "") -> dict[str, Any]:
    if decision not in ("approve", "reject", "defer", "request_revision", "narrow_scope"):
        raise GateError("unknown decision")
    if not rationale.strip():
        raise GateError("a decision needs a rationale")
    v = conn.execute("""SELECT sv.*, s.workspace_id, s.active_version_id, s.name FROM skill_version sv
                        JOIN skill s ON s.id = sv.skill_id WHERE sv.id = %s""", (version_id,)).fetchone()
    if v is None:
        raise GateError("version not found")
    if v["status"] != "candidate":
        raise GateError(f"version is {v['status']}, not a candidate")
    gate = publication_gate(conn, version_id)
    evidence = {
        "claims": [str(r["claim_version_id"]) for r in conn.execute(
            "SELECT claim_version_id FROM skill_dependency WHERE skill_version_id = %s AND claim_version_id "
            "IS NOT NULL", (version_id,))],
        "eval_runs": [str(gate["eval_run_id"])] if gate["eval_run_id"] else [],
        **{k: v["motivated_by"].get(k, []) for k in ("reflections", "memories", "findings")},
    }
    approve = decision in ("approve", "narrow_scope")
    if approve and not gate["ok"]:
        raise GateError("publication blocked", gate["reasons"])
    with conn.transaction():
        if approve:
            conn.execute("UPDATE skill_version SET status = 'approved', approved_scope = %s WHERE id = %s",
                         (scope or v["applicability"], version_id))
            conn.execute("UPDATE skill SET active_version_id = %s WHERE id = %s", (version_id, v["skill_id"]))
            outcome = "adopted"
        elif decision == "reject":
            conn.execute("UPDATE skill_version SET status = 'rejected' WHERE id = %s", (version_id,))
            outcome = "rejected"
        else:
            outcome = "deferred"
        conn.execute(
            """INSERT INTO change_decision (workspace_id, object_type, object_id, from_version_id, to_version_id,
                   decision, summary, rationale, alternatives, evidence, limitations, scope, decided_by)
               VALUES (%s,'skill',%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (v["workspace_id"], v["skill_id"], v["active_version_id"], version_id, outcome,
             f"{v['name']} v{v['version']}: {outcome}" + (" (narrowed scope)" if decision == "narrow_scope" else ""),
             rationale, alternatives, Jsonb({**evidence, "gate_warnings": gate["warnings"]}), limitations, scope,
             reviewer),
        )
        _review(conn, v["workspace_id"], "skill_version", version_id,
                "approve" if decision == "approve" else decision, rationale, reviewer, v["content_hash"])
        audit(conn, reviewer, f"skill.{outcome}", "skill_version", version_id)
    inbox.resolve(conn, "skill_candidate", version_id)
    inbox.resolve(conn, "evaluation", version_id)
    if approve:
        inbox.resolve(conn, "impact", v["skill_id"])
    return {"decision": outcome, "warnings": gate["warnings"]}


def rollback(conn: psycopg.Connection, skill_id: UUID, to_version_id: UUID, rationale: str,
             reviewer: str = "owner") -> None:
    s = conn.execute("SELECT * FROM skill WHERE id = %s", (skill_id,)).fetchone()
    target = conn.execute("SELECT * FROM skill_version WHERE id = %s AND skill_id = %s",
                          (to_version_id, skill_id)).fetchone()
    if s is None or target is None:
        raise GateError("skill or version not found")
    if target["status"] != "approved":
        raise GateError("can only roll back to a previously approved version")
    if not rationale.strip():
        raise GateError("rollback needs a rationale")
    with conn.transaction():
        conn.execute("UPDATE skill SET active_version_id = %s WHERE id = %s", (to_version_id, skill_id))
        conn.execute(
            """INSERT INTO change_decision (workspace_id, object_type, object_id, from_version_id, to_version_id,
                   decision, summary, rationale, decided_by) VALUES (%s,'skill',%s,%s,%s,'rolled_back',%s,%s,%s)""",
            (s["workspace_id"], skill_id, s["active_version_id"], to_version_id,
             f"{s['name']} rolled back to v{target['version']}", rationale, reviewer),
        )
        audit(conn, reviewer, "skill.rolled_back", "skill", skill_id, to=str(to_version_id))


def deprecate(conn: psycopg.Connection, version_id: UUID, rationale: str, reviewer: str = "owner") -> None:
    v = conn.execute("""SELECT sv.*, s.active_version_id, s.workspace_id FROM skill_version sv
                        JOIN skill s ON s.id = sv.skill_id WHERE sv.id = %s""", (version_id,)).fetchone()
    if v is None:
        raise GateError("version not found")
    if v["active_version_id"] == version_id:
        raise GateError("cannot deprecate the active version; roll back or publish another version first")
    conn.execute("UPDATE skill_version SET status = 'deprecated' WHERE id = %s", (version_id,))
    audit(conn, reviewer, "skill.deprecated", "skill_version", version_id, rationale=rationale)


def record_no_change(conn: psycopg.Connection, skill_id: UUID, *, summary: str, rationale: str,
                     evidence: dict[str, Any], reviewer: str = "owner") -> UUID:
    s = conn.execute("SELECT * FROM skill WHERE id = %s", (skill_id,)).fetchone()
    if s is None:
        raise GateError("skill not found")
    did = conn.execute(
        """INSERT INTO change_decision (workspace_id, object_type, object_id, from_version_id, to_version_id,
               decision, summary, rationale, evidence, decided_by)
           VALUES (%s,'skill',%s,%s,%s,'no_change',%s,%s,%s,%s) RETURNING id""",
        (s["workspace_id"], skill_id, s["active_version_id"], s["active_version_id"], summary, rationale,
         Jsonb(evidence), reviewer),
    ).fetchone()["id"]
    audit(conn, reviewer, "skill.no_change", "skill", skill_id)
    inbox.resolve(conn, "reflection_suggested", skill_id)
    inbox.resolve(conn, "impact", skill_id)
    return did


def auto_decide(conn: psycopg.Connection, version_id: UUID) -> dict[str, Any] | None:
    """With automatic skills on, the finished test decides instead of the owner. None when it is off.

    A version is used when the publication gate passes and it passes at least as many tests as what it would
    replace (the version in use, or Claude without the skill). Otherwise it is set aside, and the version in use
    stays. A rewrite made because claims were withdrawn retires the skill when it is set aside.
    """
    v = conn.execute("""SELECT sv.*, s.workspace_id, s.name, s.active_version_id FROM skill_version sv
                        JOIN skill s ON s.id = sv.skill_id WHERE sv.id = %s""", (version_id,)).fetchone()
    if v is None or v["status"] != "candidate" or not auto_enabled(conn, v["workspace_id"]):
        return None
    run = latest_eval(conn, version_id)
    if run is None or run["content_hash"] != v["content_hash"]:
        return None  # never decided without a finished test of exactly this content
    gate = publication_gate(conn, version_id)
    variants = (run["summary"] or {}).get("variants") or {}
    cand = (variants.get("candidate") or {}).get("pass_rate", 0.0)
    base = (variants.get("baseline") or {}).get("pass_rate")
    against = "the version in use" if v["active_version_id"] else "Claude without it"
    reasons = list(gate["reasons"])
    if gate["ok"] and base is not None and cand < base:
        reasons.append(f"it passed {cand:.0%} of the tests and {against} {base:.0%}")
    motive = v["motivated_by"] or {}
    if not reasons:
        rationale = (f"Decided by its test: it passed {cand:.0%} of the tests"
                     + (f" and {against} {base:.0%}" if base is not None else "") + ", with no must-pass test failed.")
        out = review_version(conn, version_id, decision="approve", rationale=rationale, reviewer=GATE)
        outcome = "live"
    else:
        rationale = "Set aside by its test: " + "; ".join(reasons) + "."
        out = review_version(conn, version_id, decision="reject", rationale=rationale, reviewer=GATE)
        outcome = "failed"
        if motive.get("retire_on_failure") and v["active_version_id"]:
            retire(conn, v["skill_id"], "Claims it relied on were withdrawn, and the rewrite did not pass its test.",
                   actor=GATE)
    if motive.get("topic_id"):
        conn.execute("UPDATE topic SET skill_check = coalesce(skill_check, '{}'::jsonb) || %s WHERE id = %s",
                     (Jsonb({"outcome": outcome, "skill_id": str(v["skill_id"])}), motive["topic_id"]))
    return {**out, "outcome": outcome, "rationale": rationale}


def retire(conn: psycopg.Connection, skill_id: UUID, reason: str, actor: str = "owner") -> None:
    """Stop offering a skill. It stays searchable and keeps its history; restore brings it back."""
    s = conn.execute("SELECT * FROM skill WHERE id = %s", (skill_id,)).fetchone()
    if s is None:
        raise GateError("skill not found")
    if not reason.strip():
        raise GateError("retiring a skill needs a reason")
    if s["retired_at"]:
        return
    with conn.transaction():
        conn.execute("UPDATE skill SET retired_at = now(), retired_reason = %s WHERE id = %s", (reason, skill_id))
        conn.execute(
            """INSERT INTO change_decision (workspace_id, object_type, object_id, from_version_id, decision, summary,
                   rationale, decided_by) VALUES (%s,'skill',%s,%s,'retired',%s,%s,%s)""",
            (s["workspace_id"], skill_id, s["active_version_id"], f"{s['name']} retired", reason, actor))
        audit(conn, actor, "skill.retired", "skill", skill_id, reason=reason)
    for kind in ("impact", "reflection_suggested"):
        inbox.resolve(conn, kind, skill_id)


def restore(conn: psycopg.Connection, skill_id: UUID, reason: str = "", actor: str = "owner") -> None:
    s = conn.execute("SELECT * FROM skill WHERE id = %s", (skill_id,)).fetchone()
    if s is None:
        raise GateError("skill not found")
    if not s["retired_at"]:
        return
    with conn.transaction():
        conn.execute("UPDATE skill SET retired_at = NULL, retired_reason = NULL WHERE id = %s", (skill_id,))
        conn.execute(
            """INSERT INTO change_decision (workspace_id, object_type, object_id, to_version_id, decision, summary,
                   rationale, decided_by) VALUES (%s,'skill',%s,%s,'restored',%s,%s,%s)""",
            (s["workspace_id"], skill_id, s["active_version_id"], f"{s['name']} restored",
             reason or "Brought back by the owner.", actor))
        audit(conn, actor, "skill.restored", "skill", skill_id)


def set_favorite(conn: psycopg.Connection, skill_id: UUID, on: bool) -> bool:
    row = conn.execute("UPDATE skill SET favorite_at = CASE WHEN %s THEN coalesce(favorite_at, now()) END "
                       "WHERE id = %s RETURNING favorite_at", (on, skill_id)).fetchone()
    if row is None:
        raise GateError("skill not found")
    audit(conn, "owner", "skill.favorited" if on else "skill.unfavorited", "skill", skill_id)
    return row["favorite_at"] is not None


# --------------------------------------------------------------------------- reads & export

EDITABLE = ("description", "instructions", "applicability", "exclusions", "inputs", "outputs")


def _base_version(conn: psycopg.Connection, skill_id: UUID) -> dict[str, Any] | None:
    """The version a change starts from: the one in use, or the newest when none is in use yet."""
    return conn.execute(
        """SELECT sv.* FROM skill s JOIN skill_version sv ON sv.skill_id = s.id
           WHERE s.id = %s ORDER BY sv.id = s.active_version_id DESC NULLS LAST, sv.version DESC LIMIT 1""",
        (skill_id,)).fetchone()


def edit(conn: psycopg.Connection, skill_id: UUID, fields: dict[str, Any], *, name: str | None = None,
         actor: str = "owner") -> dict[str, Any]:
    """The owner's own change: a new version from the one in use, keeping the facts it rests on. It is tested like
    any other version and its test decides; the owner can still use a version its test set aside (use_anyway)."""
    s = conn.execute("SELECT * FROM skill WHERE id = %s", (skill_id,)).fetchone()
    base = _base_version(conn, skill_id)
    if s is None or base is None:
        raise GateError("skill not found")
    name = " ".join((name or "").split())
    renamed = bool(name) and name != s["name"]
    if renamed:
        conn.execute("UPDATE skill SET name = %s WHERE id = %s", (name[:200], skill_id))
        audit(conn, actor, "skill.renamed", "skill", skill_id, name=name[:200])
    spec = {k: (fields[k] if fields.get(k) is not None else base[k]) for k in EDITABLE}
    spec.update(name=name or s["name"], permitted_tools=base["permitted_tools"])
    if content_hash({**spec, "permitted_tools": base["permitted_tools"]}) == base["content_hash"]:
        if renamed:
            return {"skill_id": skill_id, "renamed": True}
        raise GateError("nothing changed")
    deps = [str(r["claim_version_id"]) for r in conn.execute(
        "SELECT claim_version_id FROM skill_dependency WHERE skill_version_id = %s AND claim_version_id IS NOT NULL",
        (base["id"],))]
    created = create_candidate(conn, s["workspace_id"], spec, skill_id=skill_id, parent_version_id=base["id"],
                               claim_version_ids=deps, motivated_by={"edit": actor}, actor=actor)
    created["test_job_id"] = queue_test(conn, created["version_id"], actor=actor) \
        if auto_enabled(conn, s["workspace_id"]) else None
    return {**created, "renamed": renamed}


def ask_change(conn: psycopg.Connection, skill_id: UUID, change: str, actor: str = "owner") -> UUID:
    """Have Claude make the owner's change: a new version, tested like any other."""
    s = conn.execute("SELECT * FROM skill WHERE id = %s", (skill_id,)).fetchone()
    change = change.strip()
    if s is None:
        raise GateError("skill not found")
    if s["retired_at"]:
        raise GateError("restore the skill before changing it")
    if len(change) < 5:
        raise GateError("say what should change")
    jid = repo.enqueue_job(conn, s["workspace_id"], f"Change the skill {s['name']}: {change}", kind="skill_author",
                           title=f"Change skill: {s['name']}"[:200], actor=actor,
                           input={"revise_skill_id": str(skill_id), "owner_change": change[:2000],
                                  "independent_cases": False, "reasons": [f"The owner asked: {change[:300]}"]})
    audit(conn, actor, "skill.change_asked", "skill", skill_id, job_id=str(jid))
    return jid


def use_anyway(conn: psycopg.Connection, version_id: UUID, rationale: str = "", reviewer: str = "owner") -> None:
    """The owner puts a version in use whatever its test said: their call, recorded next to the test result."""
    v = conn.execute("""SELECT sv.*, s.workspace_id, s.active_version_id, s.name FROM skill_version sv
                        JOIN skill s ON s.id = sv.skill_id WHERE sv.id = %s""", (version_id,)).fetchone()
    if v is None:
        raise GateError("version not found")
    if v["status"] not in ("candidate", "rejected"):
        raise GateError(f"version {v['version']} is {v['status']}")
    run = latest_eval(conn, version_id)
    tested = (run or {}).get("summary") or {}
    with conn.transaction():
        conn.execute("UPDATE skill_version SET status = 'approved', approved_scope = applicability WHERE id = %s",
                     (version_id,))
        conn.execute("UPDATE skill SET active_version_id = %s, retired_at = NULL, retired_reason = NULL WHERE id = %s",
                     (version_id, v["skill_id"]))
        conn.execute(
            """INSERT INTO change_decision (workspace_id, object_type, object_id, from_version_id, to_version_id,
                   decision, summary, rationale, evidence, decided_by)
               VALUES (%s,'skill',%s,%s,%s,'adopted',%s,%s,%s,%s)""",
            (v["workspace_id"], v["skill_id"], v["active_version_id"], version_id,
             f"{v['name']} v{v['version']}: used by the owner",
             rationale.strip() or "The owner chose to use this version whatever its test said.",
             Jsonb({"eval_runs": [str(run["id"])] if run else [], "test": tested.get("variants") or {}}), reviewer))
        audit(conn, reviewer, "skill.used_anyway", "skill_version", version_id)
    inbox.resolve(conn, "skill_candidate", version_id)
    inbox.resolve(conn, "evaluation", version_id)


def get_skill(conn: psycopg.Connection, skill_id: UUID) -> dict[str, Any] | None:
    s = conn.execute("SELECT * FROM skill WHERE id = %s", (skill_id,)).fetchone()
    if s is None:
        return None
    s["versions"] = conn.execute("SELECT * FROM skill_version WHERE skill_id = %s ORDER BY version DESC",
                                 (skill_id,)).fetchall()
    for v in s["versions"]:
        v["dependencies"] = conn.execute(
            """SELECT d.claim_version_id, d.principle_version_id, cv.statement, cv.version, cv.claim_id,
                      cur.version AS latest_version, cur.statement AS latest_statement, cur.status AS latest_status,
                      cur.confidence, c.workspace_id,
                      (SELECT count(*) FROM evidence_link e WHERE e.claim_version_id = cur.id
                         AND e.relation = 'supports') AS sources
               FROM skill_dependency d LEFT JOIN claim_version cv ON cv.id = d.claim_version_id
               LEFT JOIN claim c ON c.id = cv.claim_id
               LEFT JOIN LATERAL (SELECT * FROM claim_version x WHERE x.claim_id = cv.claim_id
                                  ORDER BY x.version DESC LIMIT 1) cur ON true
               WHERE d.skill_version_id = %s ORDER BY cur.confidence = 'high' DESC, cv.statement""",
            (v["id"],)).fetchall()
        v["gate"] = publication_gate(conn, v["id"]) if v["status"] == "candidate" else None
    s["cases"] = conn.execute(
        """SELECT c.* FROM eval_case c JOIN skill_case sc ON sc.case_id = c.id WHERE sc.skill_id = %s
           ORDER BY c.kind, c.name""", (skill_id,)).fetchall()
    s["eval_runs"] = conn.execute(
        "SELECT * FROM eval_run WHERE skill_id = %s ORDER BY created_at DESC LIMIT 20", (skill_id,)).fetchall()
    s["executions"] = conn.execute(
        """SELECT e.id, e.input, e.output, e.created_at, sv.version, e.model, e.context->>'caller' AS app,
                  (SELECT json_agg(f ORDER BY f.created_at) FROM feedback f WHERE f.execution_id = e.id) AS feedback
           FROM skill_execution e JOIN skill_version sv ON sv.id = e.skill_version_id
           WHERE e.skill_id = %s ORDER BY e.created_at DESC LIMIT 30""", (skill_id,)).fetchall()
    s["decisions"] = conn.execute("SELECT * FROM change_decision WHERE object_id = %s ORDER BY decided_at DESC",
                                  (skill_id,)).fetchall()
    s["reflections"] = conn.execute("SELECT * FROM reflection WHERE skill_id = %s ORDER BY created_at DESC",
                                    (skill_id,)).fetchall()
    # Claude changing it on the owner's word, or rewriting it after its claims changed.
    s["changing"] = conn.execute(
        """SELECT id, status, input->>'owner_change' AS owner_change, created_at FROM research_job
           WHERE kind = 'skill_author' AND input->>'revise_skill_id' = %s
             AND status IN ('queued','running','paused','cancel_requested') ORDER BY created_at""",
        (str(skill_id),)).fetchall()
    return s


def list_skills(conn: psycopg.Connection, workspace_id: str) -> list[dict[str, Any]]:
    return conn.execute(
        """SELECT s.id, s.slug, s.name, s.capabilities, av.version AS active_version, av.description,
                  (SELECT count(*) FROM skill_version v WHERE v.skill_id = s.id AND v.status = 'candidate') AS candidates,
                  (SELECT max(version) FROM skill_version v WHERE v.skill_id = s.id) AS latest_version
           FROM skill s LEFT JOIN skill_version av ON av.id = s.active_version_id
           WHERE s.workspace_id = %s ORDER BY s.name""", (workspace_id,)).fetchall()


def export_skill_md(conn: psycopg.Connection, version_id: UUID) -> str:
    """Portable Agent Skills SKILL.md; governance metadata stays in the platform."""
    v = conn.execute("""SELECT sv.*, s.slug, s.name FROM skill_version sv JOIN skill s ON s.id = sv.skill_id
                        WHERE sv.id = %s""", (version_id,)).fetchone()
    if v is None:
        raise GateError("version not found")
    desc = v["description"].replace("\n", " ").replace('"', "'")
    parts = [
        "---", f"name: {v['slug']}", f'description: "{desc}"', "---", "",
        f"<!-- Intelligence skill {v['name']} v{v['version']} ({v['status']}), content {v['content_hash']} -->", "",
        v["instructions"].strip(), "",
    ]
    for title, key in (("When to use", "applicability"), ("Do not use when", "exclusions"),
                       ("Inputs", "inputs"), ("Outputs", "outputs")):
        if v[key].strip():
            parts += [f"## {title}", "", v[key].strip(), ""]
    return "\n".join(parts)
