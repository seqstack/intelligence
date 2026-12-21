"""The open decision on a skill, as the owner sees it: replace the version in use with the proposed one?

Everything here is read from what is already stored; no agent is asked.
* ``changes``  line by line, what the instructions said (was) and say (now)
* ``reports``  the same report in both layouts. Before the test only the version in use has written one, so its
  parts are laid out by the proposed version's own template. After the test both reports are real.
* ``test``     one entry per test case for both versions, also while the test runs
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Any
from uuid import UUID

import psycopg

from intelligence.services import skills

LIVE = ("queued", "running", "paused", "cancel_requested")
FIELDS = (("description", "What it is for"), ("applicability", "Use when"), ("exclusions", "Do not use when"),
          ("inputs", "Input"), ("outputs", "Output"))


# --------------------------------------------------------------------------- was and now

def _plain(line: str) -> str:
    """A line of instructions as plain words: no list marks, emphasis, code marks or claim ids."""
    line = re.sub(r"^\s*(?:[-*+]|\d+[.)])\s+", "", line)
    line = re.sub(r"\*\*|__|`", "", line)
    return re.sub(r"\s*\[[0-9a-f]{8}(?:[ ,][^\]]*)?\]", "", line).strip()


def _lines(text: str, title: str = "") -> list[tuple[str, str]]:
    """(section, line) pairs. Template blocks are left out: the reports show them."""
    out, section, fenced = [], title, False
    for raw in (text or "").splitlines():
        if raw.strip().startswith("```"):
            fenced = not fenced
        elif fenced or not raw.strip() or re.fullmatch(r"[\s|:-]+", raw):
            continue
        elif m := re.match(r"#{1,6}\s+(.+)", raw):
            section = re.sub(r"\s*\([^)]{16,}\)$", "", _plain(m[1]))
        elif (p := _plain(raw.strip().strip("|").replace(" | ", " · "))) and not re.fullmatch(r"\w+:", p):
            out.append((section, p))
    return out


def _words(old: str, new: str) -> tuple[list, list]:
    """Both lines as [text, changed] pieces."""
    a, b = old.split(), new.split()
    was: list[list] = []
    now: list[list] = []
    ops = SequenceMatcher(None, a, b, autojunk=False).get_opcodes()
    for n, (op, i, j, k, m) in enumerate(ops):
        # One or two shared words between two changes belong to the change: marked apart they read as noise.
        changed = op != "equal" or (0 < n < len(ops) - 1 and j - i <= 2)
        for side, words in ((was, a[i:j]), (now, b[k:m])):
            if not words:
                continue
            if side and side[-1][1] == changed:
                side[-1][0] += " " + " ".join(words)
            else:
                side.append([" ".join(words), changed])
    return was, now


def _alike(a: str, b: str) -> float:
    return SequenceMatcher(None, a.lower().split(), b.lower().split(), autojunk=False).ratio()


OUTPUT = re.compile(r"output|format|report|layout", re.I)  # sections about how the result is written
WEIGHTY = re.compile(r"\d+|\b(?:not|never|must|only|always|unless|blocking|warning|info|critical|error|high|low)\b", re.I)


def changes(old: dict[str, Any], new: dict[str, Any]) -> list[dict[str, Any]]:
    """What changed, in reading order. ``rule`` marks what may change a result and not only its wording: a line
    added or dropped outside the output section, or one with other numbers, limits or severities."""
    out: list[dict[str, Any]] = []

    def put(section: str, was: str | None, now: str | None) -> None:
        if was and now:
            w, n = _words(was, now)
            rule = {x.lower() for x in WEIGHTY.findall(was)} != {x.lower() for x in WEIGHTY.findall(now)}
        else:
            w, n, rule = [[was, False]] if was else None, [[now, False]] if now else None, True
        out.append({"section": section, "was": w, "now": n, "rule": rule and not OUTPUT.search(section)})

    for key, title in (("instructions", ""), *FIELDS):
        a, b = _lines(old.get(key) or "", title), _lines(new.get(key) or "", title)
        for op, i, j, k, m in SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
            if op == "equal":
                continue
            left, right = a[i:j], list(b[k:m])
            for section, line in left:  # a replaced line is paired with the new line most like it
                best = max(right, key=lambda r: _alike(line, r[1]), default=None)
                if best and (_alike(line, best[1]) >= .35 or (len(left) == 1 and len(right) == 1)):
                    for r in right[:right.index(best)]:
                        put(r[0], None, r[1])
                    right = right[right.index(best) + 1:]
                    put(best[0], line, best[1])
                else:
                    put(section, line, None)
            for section, line in right:
                put(section, None, line)
    ta, tb = (", ".join(sorted(v.get("permitted_tools") or [])) or "none" for v in (old, new))
    if ta != tb:
        out.append({"section": "Tools it may use", "was": [[ta, True]], "now": [[tb, True]], "rule": True})
    return out


# --------------------------------------------------------------------------- reports

KEY = re.compile(r"^(?:[-*]\s+)?(?:\*\*|__)?([A-Z][\w /&'-]{1,30}?)(?:\*\*|__)?:(?:\*\*|__)?(?:\s+(.*))?$")
TAG = re.compile(r"severity|priority|level|status|risk|verdict|result", re.I)
BODY = re.compile(r"problem|issue|finding|description|observation|note|comment|reason|explanation", re.I)
NUMBER = re.compile(r"#|no\.?|nr\.?|id|\d*", re.I)


def _cells(line: str) -> list[str]:
    return [_plain(c.replace("\\|", "|")) for c in re.split(r"(?<!\\)\|", line.strip().strip("|"))]


def parse(text: str) -> list[dict[str, str]]:
    """A report as its parts in reading order: "Label: text" lines, table rows, and other paragraphs.
    ``group`` is the heading a part stands under; ``tag`` a row's severity or status."""
    parts: list[dict[str, str]] = []
    group, head, open_key = "", None, None

    def put(label: str, body: str, kind: str, tag: str = "") -> dict[str, str]:
        parts.append({"label": label, "text": body, "group": group, "kind": kind, "tag": tag})
        return parts[-1]

    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line.startswith("|"):
            head = None
        if not line or line.startswith("```"):
            continue
        if line.startswith("|"):
            cells, open_key = _cells(line), None
            if head is None:
                head = cells
            elif not re.fullmatch(r"[\s|:-]+", line):
                named = [i for i, h in enumerate(head) if i < len(cells) and not NUMBER.fullmatch(h)]
                if not named:
                    continue
                tag = next((i for i in named if TAG.search(head[i])), None)
                first = next((i for i in named if i != tag), named[0])
                body = next((i for i in named if i not in (tag, first) and BODY.search(head[i])), None)
                if body is None:
                    body = next((i for i in named if i not in (tag, first)), None)
                put(cells[first], cells[body] if body is not None else "", "row", cells[tag] if tag is not None else "")
        elif m := re.match(r"#{1,6}\s+(.+)|\*\*([^*]+)\*\*:?$", line):
            group, open_key = _plain(m[1] or m[2]).rstrip(":"), None
        elif m := KEY.match(line):
            bullet = line[:2] in ("- ", "* ")
            if bullet and open_key:
                open_key["text"] = f"{open_key['text']} {_plain(line)}".strip()
                continue
            p = put(m[1].strip(), _plain(m[2] or ""), "line")
            group = group if bullet else ""  # a "Label:" line at the left margin ends the group above it
            p["group"] = group
            open_key = None if m[2] else p
        elif open_key is not None:
            open_key["text"] = f"{open_key['text']} {_plain(line)}".strip()
        else:
            put("", _plain(line), "text")
    return [p for p in parts if p["label"] or p["text"]]


def template(instructions: str) -> str:
    """The report layout the instructions ask for: the block with the most "Label:" lines and tables."""
    blocks = re.findall(r"```[^\n]*\n(.*?)```", instructions or "", re.S)
    weight = [sum(bool(KEY.match(x.strip())) or x.strip().startswith("|") for x in b.splitlines()) for b in blocks]
    best = max(weight, default=0)
    return blocks[weight.index(best)] if best >= 2 else ""


def _key(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


def arrange(parts: list[dict[str, str]], layout: str) -> list[dict[str, str]]:
    """The same parts in the order and groups of another layout. Parts it has no place for come last."""
    left, out = list(parts), []

    def take(want, group: str) -> None:
        for p in [p for p in left if want(p)]:
            left.remove(p)
            out.append({**p, "group": group, "tag": "" if _key(p["tag"]) == _key(group) else p["tag"]})

    group = ""
    for raw in layout.splitlines():
        line = raw.strip()
        if m := re.match(r"#{1,6}\s+(.+)", line):
            group = _plain(m[1])
        elif line.startswith("|"):
            here = group
            if not re.fullmatch(r"[\s|:-]+", line) and _key(here) in {_key(p["tag"]) for p in left if p["tag"]}:
                take(lambda p: p["kind"] == "row" and _key(p["tag"]) == _key(here), here)
            elif not here:
                take(lambda p: p["kind"] == "row", "")
        elif m := KEY.match(line):
            group, label = "", _key(m[1])
            take(lambda p: p["kind"] == "line" and _key(p["label"]) == label, "")
    return out + [{**p, "group": ""} for p in left]


def pair(a: list[dict[str, str]], b: list[dict[str, str]]) -> list[list[int]]:
    """Which part of one report is which part of the other, as index pairs."""
    scored = []
    for i, p in enumerate(a):
        for j, q in enumerate(b):
            if p["kind"] == q["kind"] and p["kind"] == "line" and _key(p["label"]) == _key(q["label"]):
                scored.append((2.0, i, j))
            elif p["kind"] == "line" and q["kind"] == "line":
                continue
            else:
                s = .5 * _alike(_key(p["label"]), _key(q["label"])) + .5 * _alike(p["text"], q["text"])
                if s >= .3:
                    scored.append((s, i, j))
    out, seen_a, seen_b = [], set(), set()
    for _, i, j in sorted(scored, key=lambda x: (-x[0], abs(x[1] - x[2]))):
        if i not in seen_a and j not in seen_b:
            seen_a.add(i), seen_b.add(j), out.append([i, j])
    return sorted(out)


def _moved(a: list[dict], b: list[dict], pairs: list[list[int]]) -> bool:
    order = [j for _, j in pairs]
    return order != sorted(order) or any(_key(a[i]["group"]) != _key(b[j]["group"]) for i, j in pairs)


MAX_PARTS = 16


def reports(c: psycopg.Connection, base: dict, cand: dict, run: dict | None) -> dict[str, Any] | None:
    """Both versions' reports on one input, or None if they can't be shown part by part."""
    last = c.execute("SELECT id, input, output, created_at FROM skill_execution WHERE skill_version_id = %s "
                     "AND output <> '' ORDER BY created_at DESC LIMIT 1", (base["id"],)).fetchone()
    if run:
        best = None
        for r in c.execute(
                """SELECT ec.id, ec.name, ec.input, b.output AS old, n.output AS new
                   FROM eval_result b JOIN eval_result n ON n.run_id = b.run_id AND n.case_id = b.case_id
                        AND n.trial = b.trial AND n.variant = 'candidate'
                   JOIN eval_case ec ON ec.id = b.case_id
                   WHERE b.run_id = %s AND b.variant = 'baseline' AND b.trial = 1 ORDER BY ec.name""", (run["id"],)):
            a, b = parse(r["old"]), parse(r["new"])
            pairs = pair(a, b)
            if len(pairs) < 3 or max(len(a), len(b)) > MAX_PARTS:
                continue
            score = (bool(last) and _alike(r["input"], last["input"]) >= .8, sum(a[i]["kind"] == "row" for i, _ in pairs),
                     len(pairs))
            if best is None or score > best[0]:
                best = (score, {"real": True, "case_id": r["id"], "about": r["name"], "old": a, "new": b, "pairs": pairs,
                                "moved": _moved(a, b, pairs)})
        return best[1] if best else None
    lay_old, lay_new = template(base["instructions"]), template(cand["instructions"])
    if not last or not lay_new or lay_old == lay_new:
        return None
    a = parse(last["output"])
    b = arrange(a, lay_new)
    pairs = pair(a, b)
    if len(pairs) < 3 or len(a) > MAX_PARTS or not _moved(a, b, pairs):
        return None
    return {"real": False, "execution_id": last["id"], "at": last["created_at"], "old": a, "new": b, "pairs": pairs,
            "moved": True}


# --------------------------------------------------------------------------- the test

def _minutes(c: psycopg.Connection, skill_id: UUID, cases: int) -> int | None:
    """How long the test should take, from this skill's last full test (or any skill's)."""
    r = c.execute(
        """SELECT extract(epoch FROM finished_at - created_at) AS s, (summary->>'cases')::int * trials AS n
           FROM eval_run WHERE status = 'completed' AND finished_at IS NOT NULL AND (summary->>'cases')::int > 0
           ORDER BY (skill_id = %s) DESC, created_at DESC LIMIT 1""", (skill_id,)).fetchone()
    return max(1, round(float(r["s"]) / r["n"] * cases / 60)) if r and r["n"] and r["s"] else None


def live_test(c: psycopg.Connection, version_id: UUID) -> dict[str, Any] | None:
    return c.execute("SELECT id, status, started_at, run_after, status_reason FROM research_job WHERE kind = 'evaluation' AND "
                     "input->>'subject_id' = %s AND status = ANY(%s) ORDER BY created_at DESC LIMIT 1",
                     (str(version_id), list(LIVE))).fetchone()


def progress(c: psycopg.Connection, job_id: UUID, skill_id: str) -> dict[str, int]:
    """Test cases finished for every version, out of all of them."""
    return c.execute(
        """SELECT count(*) FILTER (WHERE d.n >= r.need) AS done, count(*) AS total
           FROM skill_case sc LEFT JOIN LATERAL (SELECT id, trials * jsonb_array_length(variants) AS need
                FROM eval_run WHERE job_id = %s LIMIT 1) r ON true
           LEFT JOIN LATERAL (SELECT count(*) AS n FROM eval_result e WHERE e.run_id = r.id
                AND e.case_id = sc.case_id) d ON true
           WHERE sc.skill_id = %s""", (job_id, skill_id)).fetchone()


def test(c: psycopg.Connection, skill_id: UUID, cand: dict[str, Any]) -> dict[str, Any]:
    cases = c.execute("SELECT c.id, c.name, c.critical FROM eval_case c JOIN skill_case sc ON sc.case_id = c.id "
                      "WHERE sc.skill_id = %s ORDER BY c.critical DESC, c.kind, c.name", (skill_id,)).fetchall()
    job = live_test(c, cand["id"])
    out: dict[str, Any] = {"state": "none", "job": job, "run_id": None, "against": None,
                           "minutes": _minutes(c, skill_id, len(cases))}
    if job:
        run = c.execute("SELECT * FROM eval_run WHERE job_id = %s", (job["id"],)).fetchone()
        out["state"] = job["status"]
    else:
        run = skills.latest_eval(c, cand["id"])
        if run and run["content_hash"] != cand["content_hash"]:
            run = None
        if run:
            out["state"] = "done"
        else:
            ended = c.execute("SELECT status, status_reason FROM research_job WHERE kind = 'evaluation' AND input->>'subject_id' "
                              "= %s ORDER BY created_at DESC LIMIT 1", (str(cand["id"]),)).fetchone()
            if ended and ended["status"] == "failed":
                out["error"] = ended["status_reason"] or "The test stopped before it finished."
    seen: dict[tuple[str, str], bool] = {}
    if run:
        out["run_id"] = run["id"]
        base = next((v for v in run["variants"] if v["key"] == "baseline"), {})
        out["against"] = base.get("skill_version_id")
        v = out["against"] and c.execute("SELECT version FROM skill_version WHERE id = %s", (out["against"],)).fetchone()
        out["against_version"] = v["version"] if v else None
        for r in c.execute("SELECT case_id, variant, count(*) AS n, count(*) FILTER (WHERE passed) AS ok FROM eval_result "
                           "WHERE run_id = %s GROUP BY 1, 2", (run["id"],)):
            if r["n"] >= run["trials"]:
                seen[(str(r["case_id"]), r["variant"])] = r["ok"] * 2 > r["n"]  # majority, as in the summary
        if out["state"] == "done":  # cases added or removed since don't belong to this result
            tested = [x["case_id"] for x in (run["summary"] or {}).get("per_case", [])]
            known = {str(x["id"]): x for x in cases}
            added = [x for x in cases if str(x["id"]) not in tested]
            out["untested"] = len(added)
            cases = sorted((known.get(p["case_id"]) or {"id": p["case_id"], "name": p["case"], "critical": p["critical"]}
                            for p in (run["summary"] or {}).get("per_case", [])), key=lambda x: not x["critical"])
    out["cases"] = [{**x, "old": seen.get((str(x["id"]), "baseline")), "new": seen.get((str(x["id"]), "candidate"))}
                    for x in cases]
    return out


# --------------------------------------------------------------------------- the decision

def _sentences(text: str, n: int) -> str:
    """The first sentences of the first paragraph."""
    para = _plain((text or "").strip().split("\n")[0])
    return " ".join(re.split(r"(?<=[.!?])\s+(?=[A-Z\"'])", para)[:n]).strip()


def _layout_lead(name: str, r: dict[str, Any] | None) -> str:
    """What a new layout does, in a sentence, for proposals whose author didn't write one."""
    if not r or not r["moved"]:
        return ""
    top = next((i for i, j in r["pairs"] if j == 0), 0)
    first = f"puts the {r['new'][0]['label'].lower()} first" if top and r["new"][0]["label"] else ""
    groups = "groups the findings" if any(p["group"] for p in r["new"]) and not any(p["group"] for p in r["old"]) else ""
    return f"{name} {' and '.join(x for x in (first, groups) if x)}. " if first or groups else ""


def _waiting(c: psycopg.Connection, version_id: UUID) -> bool:
    return c.execute("SELECT 1 FROM inbox_item WHERE object_id = %s AND status = 'open' AND kind IN "
                     "('skill_candidate', 'evaluation')", (version_id,)).fetchone() is not None


def get(c: psycopg.Connection, skill_id: UUID) -> dict[str, Any] | None:
    """The newest proposed version against the one in use. None when nothing is proposed."""
    s = c.execute("SELECT * FROM skill WHERE id = %s", (skill_id,)).fetchone()
    cand = s and c.execute("SELECT * FROM skill_version WHERE skill_id = %s AND status = 'candidate' "
                           "ORDER BY version DESC LIMIT 1", (skill_id,)).fetchone()
    if not cand:
        return None
    base = c.execute("SELECT * FROM skill_version WHERE id = %s", (s["active_version_id"],)).fetchone()
    why = c.execute("SELECT id, assessment, detail FROM reflection WHERE id = ANY(%s::uuid[]) LIMIT 1",
                    ((cand["motivated_by"] or {}).get("reflections") or [],)).fetchone()
    t = test(c, skill_id, cand)
    run = c.execute("SELECT * FROM eval_run WHERE id = %s", (t["run_id"],)).fetchone() if t["state"] == "done" else None
    if run and (not base or t["against"] != str(base["id"])):
        run = None  # tested against another version, so its reports don't show this change
    rep = reports(c, base, cand, run) if base else None
    lead = ((why or {}).get("detail") or {}).get("lead") or (
        _layout_lead(f"Version {cand['version']}", rep) + (_sentences(why["assessment"], 2) if why else "")).strip()
    return {
        "version": {"id": cand["id"], "version": cand["version"], "created_at": cand["created_at"],
                    "description": cand["description"], "applicability": cand["applicability"],
                    "exclusions": cand["exclusions"]},
        "base": {"id": base["id"], "version": base["version"]} if base else None,
        "lead": lead, "reflection_id": why and why["id"],
        "waiting": _waiting(c, cand["id"]) or t["state"] in LIVE,
        "changes": changes(base, cand) if base else [],
        "reports": rep,
        "test": t, "gate": skills.publication_gate(c, cand["id"]),
        "auto": skills.auto_enabled(c, s["workspace_id"]),  # the test decides; the owner is not asked
    }


def inbox_text(c: psycopg.Connection, version_id: UUID) -> tuple[str, str] | None:
    """The decision as a question, and where its test stands: for Today and Reviews."""
    v = c.execute("""SELECT sv.id, sv.version, sv.content_hash, s.name, av.version AS active FROM skill_version sv
                     JOIN skill s ON s.id = sv.skill_id LEFT JOIN skill_version av ON av.id = s.active_version_id
                     WHERE sv.id = %s""", (version_id,)).fetchone()
    if v is None:
        return None
    title = (f"Replace version {v['active']} with version {v['version']}? {v['name']}" if v["active"]
             else f"Start using this skill? {v['name']}")
    if live_test(c, version_id):
        return title, "The test is running"
    run = skills.latest_eval(c, version_id)
    if run is None or run["content_hash"] != v["content_hash"]:
        return title, "Not tested yet"
    per = (run["summary"] or {}).get("per_case") or []
    ok = skills.publication_gate(c, version_id)["ok"]
    return title, (f"{'Passed the test' if ok else 'Did not pass the test'}: "
                   f"{sum(bool(x['candidate']) for x in per)} of {len(per)}")


def last_run(c: psycopg.Connection, skill_id: UUID) -> dict[str, Any] | None:
    """The latest use of the skill in two short lines: what it worked on, and what it said first."""
    e = c.execute("SELECT id, input, output, created_at FROM skill_execution WHERE skill_id = %s "
                  "ORDER BY created_at DESC LIMIT 1", (skill_id,)).fetchone()
    if e is None:
        return None
    m = re.search(r"<title>([^<]{2,120})</title>", e["input"], re.I)
    first = next((x.strip() for x in e["input"].splitlines() if x.strip()), "")
    parts = parse(e["output"] or "")
    top = next((p for p in parts if re.match(r"verdict|result|summary|conclusion|answer", p["label"], re.I)), None) \
        or (parts[0] if parts else {"text": ""})
    return {"id": e["id"], "at": e["created_at"], "title": (m[1] if m else first)[:120], "result": top["text"][:200]}


def proof(c: psycopg.Connection, version_id: UUID | None) -> dict[str, Any] | None:
    """How the version in use did in its own test."""
    run = skills.latest_eval(c, version_id) if version_id else None
    per = ((run or {}).get("summary") or {}).get("per_case") or []
    if not per:
        return None
    base = next((v for v in run["variants"] if v["key"] == "baseline"), {})
    against = base.get("skill_version_id") and c.execute("SELECT version FROM skill_version WHERE id = %s",
                                                         (base["skill_version_id"],)).fetchone()
    return {"cases": len(per), "passed": sum(bool(x["candidate"]) for x in per),
            "before": sum(bool(x["baseline"]) for x in per), "against": against["version"] if against else None}
